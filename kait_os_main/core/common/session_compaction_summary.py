from __future__ import annotations

import asyncio
import copy
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from kait_os_main.core.common.content import extract_text, has_visible_content
from kait_os_main.core.common.error_payload import normalize_websocket_close_receipt

from kait_os_main.core.common.session_compaction_provenance import (
    has_runtime_owned_session_compaction_summary_provenance,
    propagate_runtime_owned_session_compaction_summary_provenance,
)
from kait_os_main.core.common.session_compaction_candidate import (
    COMPACTION_CANDIDATE_PROMPT_SCHEMA_VERSION,
    build_compaction_source_prompt_digest,
)
from kait_os_main.core.common.observability import execution_trace_span

from kait_os_main.core.common.session_compaction_llm_provenance import (
    mark_runtime_owned_frozen_summary_llm_clone,
)
import kait_os_main.core.runtime.service_ports as service_ports
from kait_os_main.core.common.session_compaction_runtime import serialize_compaction_role
from kait_os_main.core.common.tool_result_normalizer import normalize_tool_result_value
from kait_os_main.core.context.message_timestamps import (
    MESSAGE_TIMING,
    STEERING_BUBBLE_TIME,
    message_timing_label,
    user_input_envelope,
)
from kait_os_main.core.common.tool_result_summary import summarize_tool_result
from kait_os_main.core.common.session_compaction_config import (
    COMPACTION_SUMMARY_CAPACITY_DECLARATION_KEYS,
    compaction_summary_output_reserve_is_explicit,
    resolve_compaction_summary_arc_max_chars,
    resolve_compaction_summary_capacity_declaration,
    DEFAULT_COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS,
    resolve_compaction_summary_llm_config,
    resolve_compaction_summary_max_chars,
    resolve_compaction_summary_max_tokens,
    resolve_compaction_summary_model_enabled,
    resolve_compaction_summary_output_reserve_tokens,
    resolve_compaction_summary_stream_timeout_seconds,
    resolve_compaction_strategy,
    resolve_compaction_transcript_role_max_chars,
)
from kait_os_main.core.execution.delegation_obligation import append_unchecked_delegated_workers_footer
from kait_os_main.core.common.session_compaction_summary_prompt import (
    CompactionOriginRequest,
    extract_original_user_prompt_from_compaction_summary_content,
    has_compaction_summary_content,
    normalize_compaction_summary_content_parts,
    normalize_compaction_original_user_prompt_text,
    normalize_compaction_origin_request,
    resolve_compaction_continuation_note,
    resolve_compaction_summary_language,
    unwrap_compaction_summary_text,
)
from kait_os_main.core.common.tool_turn_repair import (
    build_synthetic_tool_call,
    normalize_tool_turn_id,
    resolve_tool_call_id,
    resolve_tool_call_name,
)
from kait_os_main.schemas.message import Message

from kait_os_main.utils.json_utils import clone_json_value, clone_owned_snapshot
from kait_os_main.core.llm_direct import SemanticStablePrefixHint
from kait_os_main.core.llm_direct.utils import TokenCounter as PromptTokenCounter
from kait_os_main.core.llm_direct.token_policies import (
    parse_positive_int,
    resolve_adaptive_output_budget,
    resolve_manifest_model_max_output,
)
from kait_os_main.utils.text_truncation import format_omitted_chars_marker, truncate_text_middle

logger = logging.getLogger(__name__)


class CompactionSummaryGenerationError(RuntimeError):
    """Raised when compaction summary generation cannot produce a safe handoff."""

    def __init__(
        self,
        reason: str,
        message: str | None = None,
        *,
        diagnostic: dict[str, Any] | None = None,
    ) -> None:
        self.reason = str(reason or "summary_generation_failed").strip() or "summary_generation_failed"
        self._diagnostic = (
            {key: clone_json_value(value) for key, value in diagnostic.items()}
            if isinstance(diagnostic, dict)
            else {}
        )
        super().__init__(message or f"Compaction summary generation failed: {self.reason}")

    def as_diagnostic(self) -> dict[str, Any]:
        diagnostic = {
            key: clone_json_value(value)
            for key, value in self._diagnostic.items()
        }
        diagnostic["reason"] = self.reason
        return diagnostic


def _normalize_summary_failure_token(value: Any) -> str | None:
    normalized = str(value or "").strip()
    if not normalized or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,126}", normalized):
        return None
    return normalized


def _resolve_summary_provider_error_code(error: Exception) -> str | None:
    for candidate in (
        getattr(error, "code", None),
        getattr(error, "error_code", None),
        getattr(error, "provider_error_code", None),
    ):
        normalized = _normalize_summary_failure_token(candidate)
        if normalized:
            return normalized
    return None


@dataclass(frozen=True, slots=True)
class CompactionSummaryInvocation:
    """One immutable owner for summary preflight and the provider invocation."""

    llm: Any
    model_name: str | None
    token_counter: PromptTokenCounter
    prompt_messages: tuple[Message, ...]
    prompt_tokens: int
    context_limit: int | None
    output_reserve: int
    input_budget: int | None
    capacity_source: str
    summary_max_tokens: int
    # Opt-in strategy provenance. ``summary_llm_source`` records whether the summary
    # call ran on the main LLM ("main") or a separately bound processor ("bound").
    # ``prefix_reuse_applied`` is True only when the main system prefix actually
    # became the head of the summary system message; a requested-but-unavailable
    # reuse reports False with the reason in ``strategy_reason``.
    summary_llm_source: str = "main"
    prefix_reuse_applied: bool = False
    strategy_reason: str = "prefix_reuse_disabled"
    # Number of leading messages that belong to the shared main prefix. Source
    # extraction and projection must not treat them as compaction source evidence.
    prefix_head_count: int = 1
    # The exact source remains authoritative for continuation-state extraction.
    prepared_request: CompactionSummaryInvocation | None = None

    @property
    def admissible(self) -> bool:
        return self.input_budget is None or self.prompt_tokens <= self.input_budget


CompactionSummaryRetryCallback = Callable[
    [Exception, CompactionSummaryInvocation, Callable[[], Awaitable[str]]],
    Awaitable[str],
]


CompactionSummaryProgress = Callable[[str, int], Awaitable[None]]
_SUMMARY_PROGRESS_INTERVAL_SECONDS = 10.0


async def _report_summary_progress(
    progress: CompactionSummaryProgress | None, stage: str, characters: int = 0,
) -> None:
    if progress is None:
        return
    try:
        await progress(stage, characters)
    except Exception:  # Presentation must not turn a successful summary into a retry.
        logger.debug("[SessionCompaction] Summary progress unavailable", exc_info=True)


class CompactionSummaryCapacityExhausted(CompactionSummaryGenerationError):
    """Terminal failure when the exact closed summary atom exceeds summary-model capacity."""

    def __init__(self, invocation: CompactionSummaryInvocation) -> None:
        self.model = invocation.model_name
        self.prompt_tokens = invocation.prompt_tokens
        self.input_budget = invocation.input_budget
        self.context_limit = invocation.context_limit
        self.output_reserve = invocation.output_reserve
        self.capacity_source = invocation.capacity_source
        super().__init__(
            "compaction_summary_capacity_exhausted",
            (
                "Compaction summary capacity exhausted: "
                f"model={self.model or 'unknown'} "
                f"prompt_tokens={self.prompt_tokens} "
                f"input_budget={self.input_budget} "
                f"context_limit={self.context_limit} "
                f"output_reserve={self.output_reserve} "
                f"capacity_source={self.capacity_source}"
            ),
        )

    def as_diagnostic(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "model": self.model,
            "prompt_tokens": self.prompt_tokens,
            "input_budget": self.input_budget,
            "context_limit": self.context_limit,
            "output_reserve": self.output_reserve,
            "capacity_source": self.capacity_source,
        }

# Per-role transcript budgets are owned by session_compaction_config so each role
# can be opened or bounded independently. ``0`` means "no local cap" and is the
# default: the summary prompt already carries exact source messages, so a
# per-message ceiling here can only remove evidence. The Conversation-arc fallback
# keeps its own line budget (``compaction_summary_arc_max_chars``), which is the
# budget that actually bounds the arc.
_DEFAULT_USER_TRANSCRIPT_CHARS = DEFAULT_COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS["user"]
_DEFAULT_ASSISTANT_TRANSCRIPT_CHARS = DEFAULT_COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS["assistant"]
_DEFAULT_TOOL_TRANSCRIPT_CHARS = DEFAULT_COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS["tool"]
_DEFAULT_SYSTEM_TRANSCRIPT_CHARS = DEFAULT_COMPACTION_TRANSCRIPT_ROLE_MAX_CHARS["system"]
# Sentinel for "no local cap" when a downstream summarizer still needs a numeric
# budget. Large enough that no real transcript reaches it.
_UNCAPPED_TRANSCRIPT_CHARS = 10_000_000
_SUMMARY_PROMPT_SCAFFOLD_METADATA_KEY = "session_compaction_prompt_scaffold"
_LEADING_ASSISTANT_TOOL_CALL_BOUNDARY = "leading_assistant_tool_call_boundary"
_SUMMARY_TIMING_DIVIDER_SCAFFOLD = "conversation_time_divider"
# Wire-level tool block. Keeping the tool definitions and reasoning parameters
# identical to the main request is what lets the summary call read the provider
# cache entry the main call already wrote; removing tools or switching reasoning
# off was measured to break that cache (2026-12-22).
_SUMMARY_BLOCKED_TOOL_CHOICE = "none"
_LEADING_ASSISTANT_TOOL_CALL_BOUNDARY_TEXT = (
    "Non-source sequence boundary: the exact compaction source begins with the following "
    "assistant tool-call turn. Do not treat this boundary message as conversation evidence."
)
_ORPHAN_TOOL_RESULT_SEQUENCE_REPAIR = "orphan_tool_result_sequence_repair"
_ORPHAN_TOOL_RESULT_SEQUENCE_REPAIR_REASON = "summary_orphan_tool_result_sequence_repaired"
_CONTINUATION_CRITICAL_STATE_HEADING = "Continuation-critical state"
_CONTINUATION_CRITICAL_STATE_KEYS = (
    "owner_correction",
    "open_commitment",
    "do_not_reopen",
    "reopen_gate",
)
_CONTINUATION_CRITICAL_STATE_LINE_RE = re.compile(
    r"^-\s*(owner_correction|open_commitment|do_not_reopen|reopen_gate)\s*:\s*(\S(?:.*\S)?)\s*$"
)



_SUMMARY_PROVIDER_TOOL_BINDING_KEYS = frozenset(
    {
        "tools",
        "tool_choice",
        "functions",
        "function_call",
        "response_schema",
    }
)
_SUMMARY_PROVIDER_NATIVE_TOOL_CONFIG_KEYS = frozenset(
    {
        "web_search",
        "use_web_search",
        "file_search",
        "use_file_search",
        "code_interpreter",
        "use_code_interpreter",
        "code_interpreter_config",
        "computer",
        "use_computer",
        "computer_config",
        "mcp",
        "use_mcp",
        "mcp_config",
        "tool_search",
        "use_tool_search",
        "tool_search_config",
        "apply_patch",
        "use_apply_patch",
        "programmatic_tool_calling",
        "use_programmatic_tool_calling",
        "shell",
        "use_shell",
        "shell_config",
        "image_generation",
        "use_image_generation",
        "image_generation_config",
    }
)
_META_SUMMARY_LINE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^the user asked(?: (?:me|the assistant))? to summar(?:ize|ise)\b", re.IGNORECASE),
    re.compile(r"^the user asked for (?:a )?summar(?:y|ization)\b", re.IGNORECASE),
    re.compile(r"^the user requested (?:a )?summar(?:y|ization)\b", re.IGNORECASE),
    re.compile(r"^the conversation (?:was|is) to summar(?:ize|ise)\b", re.IGNORECASE),
    re.compile(r"^this (?:conversation|context|request) (?:was|is) (?:about|to) summar(?:ize|ise)\b", re.IGNORECASE),
    re.compile(r"^(?:the )?(?:previous|earlier) context (?:was|is) .*summar(?:ize|ise)\b", re.IGNORECASE),
    re.compile(r"^the previous context asked for (?:a )?summar(?:y|ization)\b", re.IGNORECASE),
    re.compile(r"^the earlier context (?:was|is) .*summary request\b", re.IGNORECASE),
    re.compile(r"^this summary (?:was|is) requested\b", re.IGNORECASE),
    re.compile(r"^(?:you|the assistant) (?:were|was) asked to summar(?:ize|ise)\b", re.IGNORECASE),
    re.compile(r"^the task (?:was|is) to summar(?:ize|ise)\b", re.IGNORECASE),
    re.compile(r"^latest request is to produce .*summary\b", re.IGNORECASE),
)


def resolve_compaction_summary_model_name(*, processor_config: dict[str, Any] | None, llm: Any) -> str | None:
    config = processor_config if isinstance(processor_config, dict) else {}
    llm_provider = config.get("llm_provider") if isinstance(config.get("llm_provider"), dict) else {}
    inner_provider = getattr(llm, "provider", None)
    if inner_provider is None or isinstance(inner_provider, str):
        inner_provider = None
    for candidate in (
        getattr(llm, "model", None),
        getattr(llm, "model_name", None),
        getattr(inner_provider, "model", None),
        getattr(inner_provider, "model_name", None),
        config.get("model"),
        config.get("model_name"),
        llm_provider.get("model"),
        llm_provider.get("model_name"),
    ):
        normalized = str(candidate or "").strip()
        if normalized:
            return normalized
    return None


@dataclass(frozen=True, slots=True)
class _BoundSummaryProcessor:
    """Minimal processor surface the LLM factory reads for a bound summary model.

    ``get_llm_for_processor`` only needs ``config`` and ``name``; this shim keeps the
    binding from depending on a persisted processor row.
    """

    config: dict[str, Any]
    name: str = "compaction_summary_llm"


def _bind_summary_runtime_scope(
    bound_config: dict[str, Any],
    processor_config: dict[str, Any] | None,
) -> dict[str, Any]:
    """Give the bound summary model the runtime scope its binding implies.

    ProcessorRouter injects ``runtime_user_id`` / ``runtime_session_id`` into the
    proxy config of a persisted processor. This shim bypasses that router, so the
    bound summary config carried only its own model settings and the Codex
    conversation cache key resolved to ``None``: the summary call went out with no
    ``prompt_cache_key`` and landed in an unkeyed cache bucket (measured 0% cached
    read on 24 summary calls, 2026-12-21). The scope is copied, never invented:
    the caller's compaction config first, then the live tool execution context.
    """
    scoped = dict(bound_config)
    if scoped.get("runtime_user_id") and scoped.get("runtime_session_id"):
        return scoped
    from kait_os_main.core.llm_direct.runtime_scope import resolve_runtime_scope_value

    for key in ("runtime_user_id", "runtime_session_id"):
        if scoped.get(key):
            continue
        value = resolve_runtime_scope_value(processor_config, key)
        if not value:
            context_key = "user_id" if key == "runtime_user_id" else "session_id"
            try:
                from kait_os_main.tools.tool_context import get_tool_execution_context

                value = (get_tool_execution_context() or {}).get(context_key)
            except Exception:  # noqa: BLE001 — scope binding must not break compaction.
                value = None
        if value:
            scoped[key] = value
    return scoped


def resolve_compaction_summary_llm(
    *,
    processor_config: dict[str, Any] | None,
    llm: Any,
    db: Any = None,
) -> tuple[Any, str, str]:
    """Resolve the LLM that actually runs the summary call.

    Returns ``(llm, source, reason)``.

    ``source == "main"`` is today's behavior: the summary stays a tool-free clone of
    the main LLM. ``source == "bound"`` means the opt-in separate summary model is
    active. ``source == "main_fallback"`` means the operator asked for a bound model
    but it could not be used; the reason is reported and the main model keeps the
    session continuable instead of letting a bad binding stop compaction entirely.

    A bound model must also declare its input capacity. Without a declaration the
    summary capacity gate reports ``summary_provider_capacity_unknown`` and admits
    every prompt, which is indistinguishable from having no gate at all.
    """

    enabled = resolve_compaction_summary_model_enabled(processor_config)
    if not enabled:
        return llm, "main", "summary_model_disabled"

    bound_config = resolve_compaction_summary_llm_config(processor_config)
    if bound_config is None:
        return llm, "main_fallback", "summary_model_config_missing"

    declared_capacity, capacity_source = resolve_compaction_summary_capacity_declaration(
        processor_config
    )
    if declared_capacity is None:
        logger.error(
            "[SessionCompaction] Bound summary model declares no input capacity "
            "(%s); the capacity gate would admit every prompt. Falling back to the main "
            "model for this call.",
            ", ".join(COMPACTION_SUMMARY_CAPACITY_DECLARATION_KEYS),
        )
        return llm, "main_fallback", "summary_model_capacity_undeclared"

    try:
        bound_llm = service_ports.get_llm_for_processor(
            _BoundSummaryProcessor(config=_bind_summary_runtime_scope(bound_config, processor_config)),
            db=db,
        )
    except Exception as exc:  # noqa: BLE001 - provider construction is third-party
        logger.error(
            "[SessionCompaction] Bound summary model could not be constructed (%s); "
            "falling back to the main model for this call.",
            exc,
            exc_info=True,
        )
        return llm, "main_fallback", f"summary_model_construction_failed:{type(exc).__name__}"

    if bound_llm is None:
        return llm, "main_fallback", "summary_model_construction_returned_none"

    logger.info(
        "[SessionCompaction] Summary call bound to a separate model (capacity=%s via %s)",
        declared_capacity,
        capacity_source,
    )
    return bound_llm, "bound", f"summary_model_bound:{capacity_source}"


def _strip_summary_extra_body_tool_fields(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    sanitized = dict(value)
    for key in _SUMMARY_PROVIDER_TOOL_BINDING_KEYS:
        sanitized.pop(key, None)
    return sanitized


_SUMMARY_REASONING_KEYS = (
    "reasoning",
    "reasoning_effort",
    "reasoning_profile",
    "thinking_profile",
    "show_reasoning",
)


def _disable_summary_reasoning(config: dict[str, Any]) -> dict[str, Any]:
    """Force the summary clone's reasoning off when the main LLM declares any.

    A summary clone that carries the main processor's reasoning settings but no
    explicit toggle sends no reasoning parameter at all, so a provider whose
    default is thinking ON spends the whole summary output reserve on thinking
    and returns zero text (12:45:02Z: events=14650, thinking=14649, text=0).
    Only the clone is touched; the live recursion LLM keeps its own settings.
    """
    if not any(key in config for key in _SUMMARY_REASONING_KEYS):
        return config
    reasoning = config.get("reasoning")
    if isinstance(reasoning, dict):
        config["reasoning"] = {**reasoning, "enabled": False}
    else:
        config["reasoning"] = {"enabled": False}
    return config


def _sanitize_summary_provider_config(
    config: dict[str, Any],
    *,
    strip_native_tool_config: bool,
) -> dict[str, Any]:
    sanitized = dict(config)
    for key in _SUMMARY_PROVIDER_TOOL_BINDING_KEYS:
        sanitized.pop(key, None)
    if strip_native_tool_config:
        for key in _SUMMARY_PROVIDER_NATIVE_TOOL_CONFIG_KEYS:
            sanitized.pop(key, None)

    nested_config = config.get("config")
    if isinstance(nested_config, dict):
        sanitized["config"] = _sanitize_summary_provider_config(
            nested_config,
            strip_native_tool_config=True,
        )

    extra_body = config.get("extra_body")
    if isinstance(extra_body, dict):
        sanitized["extra_body"] = _strip_summary_extra_body_tool_fields(extra_body)

    request_overrides = config.get("request_overrides")
    if isinstance(request_overrides, dict):
        sanitized["request_overrides"] = _sanitize_summary_provider_config(
            request_overrides,
            strip_native_tool_config=True,
        )
    return _disable_summary_reasoning(sanitized)


def _disable_summary_native_tool_builder(candidate: Any) -> None:
    if callable(getattr(candidate, "_build_native_tools_from_config", None)):
        candidate._build_native_tools_from_config = lambda: []


def _strip_provider_tool_binding(candidate: Any) -> Any:
    cloned = copy.copy(candidate)
    if cloned is candidate:
        raise CompactionSummaryGenerationError(
            "summary_tool_isolation_failed",
            "Summary LLM copy returned the live provider identity",
        )
    config = getattr(cloned, "config", None)
    if isinstance(config, dict):
        cloned.config = _sanitize_summary_provider_config(
            config,
            strip_native_tool_config=True,
        )
    for attribute_name, empty_value in (
        ("tools", []),
        ("tool_choice", None),
        ("response_schema", None),
    ):
        if hasattr(cloned, attribute_name):
            setattr(cloned, attribute_name, empty_value)
    _disable_summary_native_tool_builder(cloned)
    return mark_runtime_owned_frozen_summary_llm_clone(cloned)


def _block_summary_tool_selection_config(config: dict[str, Any]) -> dict[str, Any]:
    """Set the wire-level tool block on one config layer, keeping tools intact."""

    blocked = dict(config)
    if blocked.get("tools") or blocked.get("tool_choice") or "tools" in blocked:
        blocked["tool_choice"] = _SUMMARY_BLOCKED_TOOL_CHOICE
    # Codex persistent injects its clock namespace only when tool_choice is
    # None/auto. This marker keeps that injection on for the summary clone so
    # the tool list stays identical to the main request.
    blocked["_kait_prefix_preserving_tool_block"] = True
    nested_config = config.get("config")
    if isinstance(nested_config, dict):
        blocked["config"] = _block_summary_tool_selection_config(nested_config)
    extra_body = config.get("extra_body")
    if isinstance(extra_body, dict):
        body = dict(extra_body)
        if body.get("tools") or body.get("tool_choice"):
            body["tool_choice"] = _SUMMARY_BLOCKED_TOOL_CHOICE
        blocked["extra_body"] = body
    request_overrides = config.get("request_overrides")
    if isinstance(request_overrides, dict):
        blocked["request_overrides"] = _block_summary_tool_selection_config(
            request_overrides
        )
    return blocked


def _block_summary_tool_selection(candidate: Any) -> Any:
    cloned = copy.copy(candidate)
    if cloned is candidate:
        raise CompactionSummaryGenerationError(
            "summary_tool_isolation_failed",
            "Summary LLM copy returned the live provider identity",
        )
    config = getattr(cloned, "config", None)
    if isinstance(config, dict):
        cloned.config = _block_summary_tool_selection_config(config)
    if hasattr(cloned, "tool_choice"):
        cloned.tool_choice = _SUMMARY_BLOCKED_TOOL_CHOICE
    return mark_runtime_owned_frozen_summary_llm_clone(cloned)


def resolve_prefix_preserving_summary_llm(llm: Any) -> Any:
    """Clone that blocks tool *calls* without changing the cached request prefix.

    The summary call shares the main request's prompt prefix to read the provider
    cache entry the main call already wrote. That only works when the request
    prefix is byte-identical, which includes the tool definitions and the
    reasoning parameters. Dropping the tools (measured: cached tokens fell from
    7,296 to 4,032 of 7,073) or switching reasoning off (explicit
    ``reasoning_effort: none`` opened a separate cache namespace) both broke the
    hit. ``tool_choice: "none"`` keeps the definitions in the prefix and only
    blocks selection, so the model cannot emit a tool call while the cache still
    hits.

    Only clones are touched; the live recursion LLM keeps its own settings.
    """

    if llm is None:
        return None
    try:
        inner = getattr(llm, "provider", None)
        if (
            inner is not None
            and not isinstance(inner, str)
            and (callable(getattr(inner, "astream", None)) or callable(getattr(inner, "ainvoke", None)))
        ):
            wrapper = _block_summary_tool_selection(llm)
            wrapper.provider = _block_summary_tool_selection(inner)
            return wrapper
        return _block_summary_tool_selection(llm)
    except CompactionSummaryGenerationError:
        raise
    except Exception as exc:
        logger.warning(
            "[SessionCompaction] Failed to isolate summary llm from tool selection; failing closed",
            exc_info=True,
        )
        raise CompactionSummaryGenerationError("summary_tool_isolation_failed") from exc


def resolve_tool_free_summary_llm(llm: Any) -> Any:
    """Return an isolated summary-call clone with every known tool source removed.

    The overflow path hands in the recursion loop's live LLM. Summary generation
    strips wrapper/provider bindings, nested native-tool config, passthrough tool
    fields, tool choice, and structured output on clones only. The original
    recursion LLM remains untouched; inability to isolate fails closed rather than
    sending the summary through a still-bound provider.
    """
    if llm is None:
        return None
    try:
        inner = getattr(llm, "provider", None)
        if (
            inner is not None
            and not isinstance(inner, str)
            and (callable(getattr(inner, "astream", None)) or callable(getattr(inner, "ainvoke", None)))
        ):
            wrapper = _strip_provider_tool_binding(llm)
            wrapper.provider = _strip_provider_tool_binding(inner)
            return wrapper
        return _strip_provider_tool_binding(llm)
    except CompactionSummaryGenerationError:
        raise
    except Exception as exc:
        logger.warning(
            "[SessionCompaction] Failed to isolate summary llm from tool binding; failing closed",
            exc_info=True,
        )
        raise CompactionSummaryGenerationError("summary_tool_isolation_failed") from exc


def _resolve_summary_provider_target(llm: Any) -> Any:
    inner = getattr(llm, "provider", None)
    if (
        inner is not None
        and not isinstance(inner, str)
        and (callable(getattr(inner, "astream", None)) or callable(getattr(inner, "ainvoke", None)))
    ):
        return inner
    return llm


def _iter_summary_provider_config_layers(llm: Any):
    seen: set[int] = set()
    for label, owner in (("provider", _resolve_summary_provider_target(llm)), ("wrapper", llm)):
        if owner is None or id(owner) in seen:
            continue
        seen.add(id(owner))
        config = getattr(owner, "config", None)
        if not isinstance(config, dict):
            continue
        yield label, config
        nested = config.get("config")
        if isinstance(nested, dict):
            yield f"{label}.config", nested


def _safe_summary_provider_manifest(llm: Any) -> dict[str, Any] | None:
    for owner in (_resolve_summary_provider_target(llm), llm):
        if owner is None:
            continue
        try:
            manifest = getattr(owner, "manifest", None)
        except Exception:
            continue
        if isinstance(manifest, dict):
            return manifest
    return None


def _normalize_summary_model_identifier(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    for prefix in ("models/", "tunedmodels/"):
        if normalized.startswith(prefix):
            return normalized[len(prefix) :]
    return normalized


def _iter_summary_manifest_model_entries(manifest: dict[str, Any]):
    supported_models = manifest.get("supported_models")
    if isinstance(supported_models, list):
        yield from (item for item in supported_models if isinstance(item, dict))
    supported_by_auth = manifest.get("supported_models_by_auth_mode")
    if isinstance(supported_by_auth, dict):
        for model_list in supported_by_auth.values():
            if isinstance(model_list, list):
                yield from (item for item in model_list if isinstance(item, dict))


def _summary_manifest_model_matches(model_info: dict[str, Any], model_name: str | None) -> bool:
    normalized_model = _normalize_summary_model_identifier(model_name)
    if not normalized_model:
        return False
    candidates: list[Any] = [model_info.get("id"), model_info.get("api_alias")]
    aliases = model_info.get("aliases")
    if isinstance(aliases, list):
        candidates.extend(aliases)
    cloud_ids = model_info.get("cloud_ids")
    if isinstance(cloud_ids, dict):
        candidates.extend(cloud_ids.values())
    return any(
        normalized_model == normalized_candidate
        or normalized_model.startswith(f"{normalized_candidate}-")
        for normalized_candidate in map(_normalize_summary_model_identifier, candidates)
        if normalized_candidate
    )


def _parse_summary_capacity_value(value: Any) -> int | None:
    if isinstance(value, dict):
        for key in ("tokens", "max_tokens", "value"):
            parsed = parse_positive_int(value.get(key))
            if parsed is not None:
                return parsed
        return None
    return parse_positive_int(value)


def _resolve_summary_input_capacity(
    *,
    llm: Any,
    model_name: str | None,
) -> tuple[int | None, str, bool]:
    direct_input_keys = ("max_input_tokens", "input_token_limit")
    shared_context_keys = ("context_window", "max_context_tokens", "context_length")
    for label, config in _iter_summary_provider_config_layers(llm):
        for key in (*direct_input_keys, *shared_context_keys):
            parsed = _parse_summary_capacity_value(config.get(key))
            if parsed is not None:
                return parsed, f"{label}.config.{key}", key in direct_input_keys

    manifest = _safe_summary_provider_manifest(llm)
    if isinstance(manifest, dict):
        for model_info in _iter_summary_manifest_model_entries(manifest):
            if not _summary_manifest_model_matches(model_info, model_name):
                continue
            for key in (*direct_input_keys, *shared_context_keys):
                parsed = _parse_summary_capacity_value(model_info.get(key))
                if parsed is not None:
                    return parsed, f"provider.manifest.{key}", key in direct_input_keys
    return None, "summary_provider_capacity_unknown", False


def _summary_inherits_main_reasoning(prefix_source_llm: Any) -> bool:
    """True when the summary clone will keep the main request's reasoning.

    The prefix-preserving summary clone keeps the main request's reasoning
    parameters byte-identical, because switching them off opens a separate
    cache namespace. Those reasoning tokens are drawn from the same output
    ceiling as the capsule body.
    """

    for _label, config in _iter_summary_provider_config_layers(prefix_source_llm):
        reasoning = config.get("reasoning")
        if isinstance(reasoning, dict):
            if reasoning.get("enabled") is False:
                continue
            if reasoning:
                return True
        if config.get("reasoning_effort"):
            return True
    return False


def _resolve_summary_output_reserve(
    *,
    llm: Any,
    model_name: str | None,
    configured_output_reserve: int,
    reserve_is_explicit: bool,
    inherits_main_reasoning: bool = False,
) -> tuple[int, str]:
    requested = parse_positive_int(configured_output_reserve)
    if requested is None:
        # Defensive compatibility only; the config resolver currently always
        # returns a positive summary-specific default.
        requested = resolve_adaptive_output_budget()
        source = "summary_output_reserve_fallback"
    else:
        source = "processor_config.compaction_summary_output_reserve_tokens"

    manifest = _safe_summary_provider_manifest(llm)
    model_max_output = resolve_manifest_model_max_output(manifest, model_name)
    if model_max_output is not None and requested > model_max_output:
        return model_max_output, f"{source}; clamped_to_provider_manifest_max_output"

    if not reserve_is_explicit:
        provider = _resolve_summary_provider_target(llm)
        resolver = getattr(provider, "_resolve_max_tokens", None)
        provider_capacity: int | None = None
        if callable(resolver):
            try:
                provider_capacity = parse_positive_int(resolver())
            except Exception:
                provider_capacity = None
        provider_default = provider_capacity
        if provider_default is None:
            for _label, config in _iter_summary_provider_config_layers(llm):
                for key in ("max_tokens", "output_token_limit", "max_output_tokens"):
                    provider_default = parse_positive_int(config.get(key))
                    if provider_default is not None:
                        break
                if provider_default is not None:
                    break
        # Only the provider's own resolver reports a capacity. A value read from
        # the config layers is the processor's main-call max_tokens (measured
        # 2026-12-24: 30_000 on Aria), and clamping the summary reserve to it put
        # the ceiling back at 30_000 and killed six turns at
        # finish_reason=length. That value may still raise the reserve when
        # reasoning is inherited, but it must not lower it.
        if (
            provider_capacity is not None
            and provider_capacity < requested
        ):
            return provider_capacity, f"{source}; compatible_provider_default"
        # When the input budget is carved out of the same context window
        # (input_budget = context_window - output_reserve), a reserve larger than
        # the window leaves no room for the prompt at all: measured 2026-12-24,
        # a 100_000 reserve on a 100_000 window produced input_budget=0 and a
        # 2_351-token prompt was refused. A processor that declares its input
        # limit directly (Aria: input_token_limit 220_000) does not share the
        # window, so its reserve stands.
        _context_limit, _capacity_source, _is_direct_input_limit = (
            _resolve_summary_input_capacity(llm=llm, model_name=model_name)
        )
        shares_context_window = isinstance(_context_limit, int) and not _is_direct_input_limit
        if (
            shares_context_window
            and provider_default is not None
            and provider_default < requested
        ):
            return provider_default, f"{source}; compatible_provider_default"
        if (
            inherits_main_reasoning
            and provider_default is not None
            and provider_default > requested
        ):
            # The summary call keeps the main request's reasoning parameters so the
            # cached prefix stays byte-identical, and reasoning tokens are drawn from
            # the same output ceiling as the capsule body. Measured 2026-12-23: six of
            # 24 summary calls stopped at exactly 16384 reported output tokens while
            # the stored capsule body held only 4708-10039 tokens. The main call's own
            # max_tokens is the ceiling the provider already accepts.
            ceiling = provider_default
            if model_max_output is not None and ceiling > model_max_output:
                ceiling = model_max_output
            return (
                ceiling,
                f"{source}; raised_to_main_call_ceiling_for_inherited_reasoning",
            )
    return requested, source


def _configure_summary_output_reserve(llm: Any, output_reserve: int) -> None:
    seen: set[int] = set()
    for owner in (_resolve_summary_provider_target(llm), llm):
        if owner is None or id(owner) in seen:
            continue
        seen.add(id(owner))
        current = getattr(owner, "config", None)
        config = dict(current) if isinstance(current, dict) else {}
        config["max_tokens"] = output_reserve
        config["output_token_limit"] = output_reserve
        config["max_output_tokens"] = output_reserve
        try:
            owner.config = config
        except Exception:
            logger.debug(
                "[SessionCompaction] Summary output reserve could not be projected onto %s",
                type(owner).__name__,
                exc_info=True,
            )


_SUMMARY_CONTEXT_WINDOW_KEYS = ("context_window", "max_context_tokens", "context_length")
# Measured 2026-12-24 (session a055edbd, 2_116 main calls): the provider-reported
# input exceeded the local prompt+tools estimate by p50 2_302 / p95 9_072 / max
# 16_267 tokens; summary calls with their own tool payload: max 8_284. The reserve
# clamp keeps this much slack so input + max_tokens stays inside the window.
_SUMMARY_WINDOW_MARGIN_TOKENS = 12_288


def _resolve_summary_context_window(
    *,
    llm: Any,
    model_name: str | None,
) -> tuple[int | None, str]:
    """Resolve the provider's context window (input and output share it).

    Deliberately not ``_resolve_summary_input_capacity``: a processor that declares
    ``input_token_limit`` (Aria: 200_000) owns its input budget but not the provider
    window, which is what the output reserve has to fit inside.
    """
    for label, config in _iter_summary_provider_config_layers(llm):
        for key in _SUMMARY_CONTEXT_WINDOW_KEYS:
            parsed = _parse_summary_capacity_value(config.get(key))
            if parsed is not None:
                return parsed, f"{label}.config.{key}"
    manifest = _safe_summary_provider_manifest(llm)
    if isinstance(manifest, dict):
        for model_info in _iter_summary_manifest_model_entries(manifest):
            if not _summary_manifest_model_matches(model_info, model_name):
                continue
            for key in _SUMMARY_CONTEXT_WINDOW_KEYS:
                parsed = _parse_summary_capacity_value(model_info.get(key))
                if parsed is not None:
                    return parsed, f"provider.manifest.{key}"
    return None, "summary_context_window_unknown"


def _count_summary_tool_definition_tokens(
    *,
    llm: Any,
    prompt_messages: Sequence[Message],
    token_counter: Any,
) -> int:
    """Tool-schema tokens the summary wire carries next to the prompt.

    The prefix-preserving summary clone keeps the main request's tool list and only
    blocks selection (``tool_choice: "none"``), so the provider counts those
    definitions inside the same window. Measured 2026-12-24: 30_269-34_615 tokens.
    """
    for owner in (_resolve_summary_provider_target(llm), llm):
        getter = getattr(owner, "get_prompt_tools_payload", None)
        if not callable(getter):
            continue
        try:
            payload = getter(list(prompt_messages), streaming=True)
        except Exception:
            logger.debug(
                "[SessionCompaction] Summary tool payload unavailable from %s",
                type(owner).__name__,
                exc_info=True,
            )
            continue
        try:
            return int(token_counter.count_tool_definition_tokens(payload))
        except Exception:
            logger.debug(
                "[SessionCompaction] Summary tool token count failed for %s",
                type(owner).__name__,
                exc_info=True,
            )
            continue
    return 0


def _clamp_summary_output_reserve_to_window(
    *,
    output_reserve: int,
    window_tokens: int | None,
    prompt_tokens: int,
    tool_tokens: int,
) -> tuple[int, str | None]:
    """Return the output reserve the remaining window can actually pay for.

    The reserve is sent as ``max_tokens``. When prompt + tools + reserve exceed the
    provider window, the provider cuts the capsule at ``finish_reason=length`` and
    the turn dies (measured 2026-12-24: ``summary_output_truncated`` at iteration
    348). When nothing positive fits, the reserve is left untouched so the existing
    admissibility gate reports the capacity failure with its own numbers.
    """
    if not isinstance(window_tokens, int) or window_tokens <= 0:
        return output_reserve, None
    room = window_tokens - (prompt_tokens + tool_tokens) - _SUMMARY_WINDOW_MARGIN_TOKENS
    if room <= 0 or room >= output_reserve:
        return output_reserve, None
    return max(room, 1), "clamped_to_context_window_remaining"


def _build_summary_token_counter(model_name: str | None) -> PromptTokenCounter:
    return PromptTokenCounter(model=model_name)


def _resolve_summary_provider_name(llm: Any) -> str | None:
    """Provider label for the summary cache receipt, resolved like the input counter."""
    target = _resolve_summary_provider_target(llm)
    config = getattr(target, "config", None)
    provider = config.get("__base_provider_name") if isinstance(config, dict) else None
    if not isinstance(provider, str) or not provider.strip():
        name_reader = getattr(target, "get_provider_name", None)
        provider = name_reader() if callable(name_reader) else None
    if not isinstance(provider, str) or not provider.strip():
        provider = getattr(target, "provider_name", None)
    return provider.strip() if isinstance(provider, str) and provider.strip() else None


def _build_summary_input_counter(model_name: str | None, llm: Any) -> PromptTokenCounter:
    # Resolve from the selected, isolated invocation, not the main processor
    # or the requested binding (which may have fallen back). Profiles use the
    # registry's base transport rather than their public display name.
    target = _resolve_summary_provider_target(llm)
    config = getattr(target, "config", None)
    provider = config.get("__base_provider_name") if isinstance(config, dict) else None
    if not isinstance(provider, str) or not provider.strip():
        name_reader = getattr(target, "get_provider_name", None)
        provider = name_reader() if callable(name_reader) else None
    if isinstance(provider, str) and provider.strip():
        return PromptTokenCounter(model=model_name, provider=provider)
    return _build_summary_token_counter(model_name)


def _count_text_tokens(text: str, *, token_counter: PromptTokenCounter) -> int:
    cleaned = str(text or "").strip()
    if not cleaned:
        return 0
    return int(token_counter.count_messages_tokens([Message.user(cleaned)]))


def _truncate_text_to_token_budget(
    text: str,
    *,
    max_tokens: int,
    token_counter: PromptTokenCounter,
) -> str:
    """Apply an explicit compact-summary storage ceiling when configured.

    Compact summaries are context-replacement handoffs, so the default value
    remains unlimited (0).  When an operator or test provides a positive
    ``compaction_summary_max_tokens`` ceiling, storing an oversized fallback or
    model summary would violate the caller's budget contract; in that case this
    function trims through the shared middle-preserving text truncation owner so
    the latest handoff tail is not silently dropped.
    """
    cleaned = str(text or "").strip()
    if not cleaned or not isinstance(max_tokens, int) or max_tokens <= 0:
        return cleaned
    if _count_text_tokens(cleaned, token_counter=token_counter) <= max_tokens:
        return cleaned

    marker = format_omitted_chars_marker(len(cleaned))
    best = marker if _count_text_tokens(marker, token_counter=token_counter) <= max_tokens else ""
    low = 0
    high = len(cleaned)
    while low <= high:
        mid = (low + high) // 2
        candidate = truncate_text_middle(cleaned, max_chars=mid).strip()
        if candidate and _count_text_tokens(candidate, token_counter=token_counter) <= max_tokens:
            best = candidate
            low = mid + 1
        else:
            high = mid - 1
    return best.strip()



def enforce_compaction_summary_budget(
    summary: str,
    *,
    processor_config: dict[str, Any] | None,
    model_name: str | None = None,
) -> str:
    text = str(summary or "").strip()
    if not text:
        return ""
    summary_max_chars = resolve_compaction_summary_max_chars(processor_config)
    if isinstance(summary_max_chars, int) and summary_max_chars > 0 and len(text) > summary_max_chars:
        text = truncate_text_middle(text, max_chars=summary_max_chars).strip()
    summary_max_tokens = resolve_compaction_summary_max_tokens(processor_config)
    if isinstance(summary_max_tokens, int) and summary_max_tokens > 0:
        token_counter = _build_summary_token_counter(model_name)
        text = _truncate_text_to_token_budget(
            text,
            max_tokens=summary_max_tokens,
            token_counter=token_counter,
        )
    return text


def _resolve_transcript_message_char_cap(
    role: str,
    processor_config: dict[str, Any] | None = None,
) -> int:
    return resolve_compaction_transcript_role_max_chars(processor_config, role)


CompactionRow = tuple[int | None, str, Any]
CompactionCandidateItem = dict[str, Any]


def _extract_compaction_content_text(content: Any) -> str:
    if has_compaction_summary_content(content):
        normalized_content = normalize_compaction_summary_content_parts(content)
        return unwrap_compaction_summary_text(extract_text(normalized_content)).strip()
    return extract_text(content).strip()


def _summarize_tool_result_payload(value: Any, *, max_len: int = 240) -> str:
    normalized_value = normalize_tool_result_value(value)
    summary = summarize_tool_result(normalized_value, max_len=max_len).strip()
    return " ".join(summary.split()).strip()


def _render_bounded_tool_result_payload(
    value: Any,
    *,
    max_item_chars: int,
    tool_call_id: str = "",
    line_prefix: str = "",
) -> str:
    result_prefix = f"Tool result for {tool_call_id}: " if tool_call_id else ""
    if max_item_chars <= 0:
        # ``0`` means no local cap. The caller owns the transcript budget (for the
        # Conversation-arc fallback that is ``compaction_summary_arc_max_chars``),
        # so this renderer must not impose a silent ceiling of its own.
        summary = _summarize_tool_result_payload(value, max_len=_UNCAPPED_TRANSCRIPT_CHARS)
        if not summary:
            return ""
        return f"{line_prefix}{result_prefix}{summary}"
    summary_budget = max(1, max_item_chars - len(line_prefix) - len(result_prefix))
    summary = _summarize_tool_result_payload(value, max_len=summary_budget)
    if not summary:
        return ""
    rendered = f"{line_prefix}{result_prefix}{summary}"
    if len(rendered) > max_item_chars:
        return truncate_text_middle(rendered, max_chars=max_item_chars).strip()
    return rendered


def _effective_transcript_summary_budget(max_item_chars: int) -> int:
    return max_item_chars if max_item_chars > 0 else _UNCAPPED_TRANSCRIPT_CHARS


def _apply_transcript_char_cap(text: str, max_chars: int) -> str:
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    return truncate_text_middle(text, max_chars=max_chars).strip()


def _has_compaction_renderable_payload(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bool(value)
    if isinstance(value, dict):
        if not value:
            return False
        if has_visible_content(value):
            return True
        return any(_has_compaction_renderable_payload(item) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        if not value:
            return False
        return any(_has_compaction_renderable_payload(item) for item in value)
    return True


def _is_structured_placeholder_text(value: str) -> bool:
    normalized = " ".join(str(value or "").strip().lower().split())
    if not normalized:
        return False
    placeholder_markers = (
        "structured/non-text content only",
        "structured/non-text tool result",
        "assistant structured/non-text content only",
        "tool structured/non-text content only",
    )
    return any(marker in normalized for marker in placeholder_markers)


def _extract_tool_call_name(tool_call: Any) -> str:
    if not isinstance(tool_call, dict):
        return ""
    return str(
        tool_call.get("name")
        or (tool_call.get("function") or {}).get("name")
        or tool_call.get("tool_name")
        or ""
    ).strip()


def _extract_tool_call_id(tool_call: Any) -> str:
    if not isinstance(tool_call, dict):
        return ""
    return str(
        tool_call.get("id")
        or tool_call.get("tool_call_id")
        or tool_call.get("tool_use_id")
        or ""
    ).strip()


def _render_canonical_turn_transcript_entry_text(
    transcript: list[dict[str, Any]] | None,
    *,
    max_item_chars: int,
) -> str:
    normalized_transcript = service_ports.normalize_canonical_turn_transcript(transcript)
    if not normalized_transcript:
        return ""

    rendered_lines: list[str] = []
    for item in normalized_transcript:
        role = serialize_compaction_role(item.get("role"))
        content = item.get("content")
        tool_calls = item.get("tool_calls") if isinstance(item.get("tool_calls"), list) else []
        tool_call_id = str(item.get("tool_call_id") or "").strip()

        if role == "assistant":
            text = _extract_compaction_content_text(content)
            if text:
                rendered_lines.append(
                    f"[assistant] {_apply_transcript_char_cap(text, max_item_chars)}"
                )
            for tool_call in tool_calls:
                tool_name = _extract_tool_call_name(tool_call)
                tool_id = _extract_tool_call_id(tool_call)
                if tool_name or tool_id:
                    suffix = f" ({tool_id})" if tool_id else ""
                    rendered_lines.append(f"[assistant] Tool call: {tool_name or 'unknown_tool'}{suffix}")
            continue

        if role == "tool":
            if _has_compaction_renderable_payload(content):
                rendered = _render_bounded_tool_result_payload(
                    content,
                    max_item_chars=max_item_chars,
                    line_prefix="[tool] ",
                )
                if rendered:
                    rendered_lines.append(rendered)
                    continue
            if tool_call_id:
                rendered_lines.append(f"[tool] Tool result for {tool_call_id} (structured/non-text content only)")
                continue
            rendered_lines.append("[tool] Structured/non-text tool result")
            continue

        text = _extract_compaction_content_text(content)
        if text:
            rendered_lines.append(
                f"[{role}] {_apply_transcript_char_cap(text, max_item_chars)}"
            )

    collapsed = []
    for line in rendered_lines:
        compacted = " ".join(str(line or "").split()).strip()
        if not compacted:
            continue
        collapsed.append(compacted)
    return "\n".join(collapsed).strip()


def _render_compaction_entry_text(
    *,
    order: int | None,
    role: str,
    content: Any,
    candidate_item: CompactionCandidateItem | None = None,
    processor_config: dict[str, Any] | None = None,
) -> str:
    normalized_role = serialize_compaction_role(role)
    max_item_chars = _resolve_transcript_message_char_cap(normalized_role, processor_config)

    metadata = candidate_item.get("metadata") if isinstance(candidate_item, dict) else None
    canonical_turn_transcript = metadata.get("canonical_turn_transcript") if isinstance(metadata, dict) else None
    canonical_text = _render_canonical_turn_transcript_entry_text(
        canonical_turn_transcript,
        max_item_chars=max_item_chars,
    )
    if canonical_text and not _is_structured_placeholder_text(canonical_text):
        return canonical_text

    if normalized_role == "tool" and _has_compaction_renderable_payload(content):
        tool_call_id = str(candidate_item.get("tool_call_id") or "").strip() if isinstance(candidate_item, dict) else ""
        rendered = _render_bounded_tool_result_payload(
            content,
            max_item_chars=max_item_chars,
            tool_call_id=tool_call_id,
        )
        if rendered:
            return rendered

    text = _extract_compaction_content_text(content)
    if text:
        compacted = " ".join(text.split()).strip()
        return _apply_transcript_char_cap(compacted, max_item_chars)

    if isinstance(candidate_item, dict):
        tool_calls = candidate_item.get("tool_calls") if isinstance(candidate_item.get("tool_calls"), list) else []
        if tool_calls:
            tool_labels: list[str] = []
            for tool_call in tool_calls:
                tool_name = _extract_tool_call_name(tool_call)
                tool_id = _extract_tool_call_id(tool_call)
                if tool_name or tool_id:
                    suffix = f" ({tool_id})" if tool_id else ""
                    tool_labels.append(f"Tool call: {tool_name or 'unknown_tool'}{suffix}")
            if tool_labels:
                return " | ".join(tool_labels[:4])

        tool_call_id = str(candidate_item.get("tool_call_id") or "").strip()
        if tool_call_id:
            if _has_compaction_renderable_payload(content):
                summary = _summarize_tool_result_payload(
                    content,
                    max_len=_effective_transcript_summary_budget(max_item_chars),
                )
                if summary:
                    return f"Tool result for {tool_call_id}: {summary}"
            return f"Tool result for {tool_call_id} (structured/non-text content only)"

    if _has_compaction_renderable_payload(content):
        summary = _summarize_tool_result_payload(
            content,
            max_len=_effective_transcript_summary_budget(max_item_chars),
        )
        if summary:
            return summary

    if normalized_role == "assistant":
        return "(assistant structured/non-text content only)"
    if normalized_role == "tool":
        return "(tool structured/non-text content only)"
    return "(structured/non-text content only)"


def _iter_compaction_entries(
    rows: list[CompactionRow],
    *,
    candidate_items: list[CompactionCandidateItem] | None = None,
) -> list[tuple[int | None, str, Any, CompactionCandidateItem | None]]:
    if not candidate_items:
        return [(order, role, content, None) for order, role, content in rows]
    if len(candidate_items) != len(rows):
        logger.warning(
            "[SessionCompaction] candidate_items length mismatch; ignoring structured candidates (%s != %s)",
            len(candidate_items),
            len(rows),
        )
        return [(order, role, content, None) for order, role, content in rows]
    return [
        (order, role, content, candidate_items[idx] if isinstance(candidate_items[idx], dict) else None)
        for idx, (order, role, content) in enumerate(rows)
    ]


def build_compaction_transcript(
    rows: list[tuple[int | None, str, Any]],
    *,
    candidate_items: list[CompactionCandidateItem] | None = None,
    transcript_max_tokens: int | None = None,
    transcript_max_chars: int | None = None,
    model_name: str | None = None,
    processor_config: dict[str, Any] | None = None,
) -> str:
    # ``transcript_max_chars`` used to be accepted and then discarded, so every
    # caller that set it silently got the role defaults. It is now an explicit
    # global override applied on top of ``processor_config``.
    effective_config: dict[str, Any] | None = processor_config
    if transcript_max_chars is not None:
        effective_config = dict(processor_config or {})
        effective_config["compaction_transcript_max_chars"] = transcript_max_chars
    _ = (transcript_max_tokens, model_name)
    retained_lines: list[str] = []
    entries = _iter_compaction_entries(rows, candidate_items=candidate_items)
    for order, role, content, candidate_item in reversed(entries):
        compacted = _render_compaction_entry_text(
            order=order,
            role=role,
            content=content,
            candidate_item=candidate_item,
            processor_config=effective_config,
        )
        if not compacted:
            continue
        normalized_role = serialize_compaction_role(role)
        prefix = f"[order={order}] [{normalized_role}] " if order is not None else f"[{normalized_role}] "
        retained_lines.append(f"{prefix}{compacted}")
    return "\n".join(reversed(retained_lines)).strip()


def _extract_summary_text_from_payload(response: Any) -> str:
    if response is None:
        return ""
    if isinstance(response, str):
        return response.strip()
    if isinstance(response, list):
        return extract_text(response).strip()
    if isinstance(response, dict):
        for key in ("text", "content", "message", "output"):
            value = response.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, list):
                text = extract_text(value).strip()
                if text:
                    return text
    content = getattr(response, "content", None)
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return extract_text(content).strip()
    return extract_text(response).strip()


# Structured local-request refusals that must survive the summary boundary with
# their own reason instead of collapsing into the generic stream-error bucket.
# The byte-budget refusal is a deterministic pre-send decision: nothing was
# sent, so it is not a transport cutoff and must stay distinguishable for
# callers that decide how to split an oversized summary request.
_SUMMARY_LOCAL_REQUEST_FAILURE_REASONS = frozenset({"request_byte_budget_exceeded"})


def _resolve_summary_stream_failure_reason(event: dict[str, Any]) -> str:
    """Map a structured ``stream_error`` onto a stable summary failure reason.

    Only owner-emitted structured classifier fields decide this. The
    human-readable ``error`` text is never parsed here: a provider, tool or
    source message that merely mentions a byte budget must not be able to forge
    a local split verdict. Anything unrecognized keeps the historical
    ``llm_stream_error`` bucket.
    """

    cutoff_kind = _normalize_summary_failure_token(event.get("stream_cutoff_kind"))
    if cutoff_kind == "provider_stream_transport_closed":
        return "llm_stream_transport_cutoff"
    if cutoff_kind in _SUMMARY_LOCAL_REQUEST_FAILURE_REASONS:
        return cutoff_kind
    return "llm_stream_error"


def _extract_summary_text_from_stream_event(event: Any) -> str:
    if isinstance(event, dict) and str(event.get("type") or "").strip().lower() == "stream_error":
        normalized_event = normalize_websocket_close_receipt(event)
        diagnostic_keys = (
            "provider",
            "provider_transport",
            "active_transport",
            "openai_response_id",
            "response_status",
            "terminal_event_observed",
            "stream_cutoff_fault_domain",
            "stream_cutoff_kind",
            "stream_cutoff_evidence",
            "transport_failure_reason",
            "transport_retryable",
            "codex_websocket_request_bytes",
            "codex_websocket_request_byte_budget",
            "codex_websocket_original_request_bytes",
            "codex_websocket_close_code",
            "codex_websocket_close_reason",
            "same_response_recovery_result",
            "same_response_recovery_blocked_reason",
            "terminal_recovery_supported",
            "terminal_recovery_skip_reason",
            "retry_provenance",
            "emitted_payload_count",
            "partial_output_preserved",
            "safe_to_non_stream_recreate",
        )
        diagnostic = {
            key: clone_json_value(normalized_event[key])
            for key in diagnostic_keys
            if key in normalized_event
        }
        reason = _resolve_summary_stream_failure_reason(event)
        raise CompactionSummaryGenerationError(
            reason,
            str(event.get("error") or f"Compaction summary stream failed: {reason}"),
            diagnostic=diagnostic,
        )
    if event is None:
        return ""
    if isinstance(event, str):
        return event
    if isinstance(event, list):
        return extract_text(event)
    if isinstance(event, dict):
        event_type = str(event.get("type") or "").strip().lower()
        if event_type == "content":
            content = event.get("content")
            if isinstance(content, str):
                return content
            return extract_text(content)
        if event_type in {"thinking", "usage_metadata", "tool_call", "tool_result"}:
            return ""
        for key in ("content", "text", "message", "output"):
            value = event.get(key)
            if isinstance(value, str):
                text = value
            else:
                text = extract_text(value)
            if text:
                return text
        return ""
    if isinstance(getattr(event, "content", None), str):
        return getattr(event, "content")
    return extract_text(event)


def _looks_like_ungrounded_meta_pointer_line(line: str) -> bool:
    normalized = " ".join(str(line or "").strip().split())
    if not normalized:
        return False
    normalized = normalized.lstrip("-* ").strip()
    lowered = normalized.lower()
    pointer_markers = (
        "earlier we ",
        "previously we ",
        "above we ",
        "as discussed above",
        "as mentioned above",
        "as previously discussed",
        "from the previous context",
        "in the previous context",
        "아까 ",
        "위에서 ",
        "이전에 ",
        "앞서 ",
    )
    work_markers = (
        "investigated",
        "looked into",
        "checked",
        "reviewed",
        "discussed",
        "researched",
        "조사",
        "확인",
        "논의",
        "검토",
    )
    if not any(marker in lowered for marker in pointer_markers):
        return False
    if not any(marker in lowered for marker in work_markers):
        return False

    # A meta-pointer becomes useful only when it carries concrete findings/evidence.
    evidence_markers = (
        " found ",
        " confirmed ",
        " evidence",
        " because ",
        " result",
        " ssot",
        " official",
        " according to ",
        " source",
        " test",
        " log",
        " path",
        " file",
        "`",
        "http://",
        "https://",
        "근거",
        "결과",
        "확인된 사실",
        "공식",
        "파일",
        "테스트",
        "로그",
    )
    return not any(marker in lowered for marker in evidence_markers)


def _looks_like_meta_summary_line(line: str, *, allow_ungrounded_pointers: bool = False) -> bool:
    normalized = " ".join(str(line or "").strip().split())
    if not normalized:
        return False
    normalized = normalized.lstrip("-* ").strip()
    lowered = normalized.lower()
    if lowered.startswith(("mode=", "trigger_reason=", "keep total length within ")):
        return True
    if any(pattern.match(normalized) for pattern in _META_SUMMARY_LINE_PATTERNS):
        return True
    if allow_ungrounded_pointers:
        return False
    return _looks_like_ungrounded_meta_pointer_line(normalized)


def _normalize_active_user_text(value: Any) -> str:
    if has_compaction_summary_content(value):
        extracted = extract_original_user_prompt_from_compaction_summary_content(value)
        return normalize_compaction_original_user_prompt_text(extracted)
    normalized = normalize_compaction_original_user_prompt_text(extract_text(value))
    return " ".join(normalized.split()).strip()


def _normalize_boundary_compare_text(value: str) -> str:
    normalized = " ".join(str(value or "").strip().split())
    normalized = normalized.lstrip("-* ").strip()
    return normalized


def _boundary_line_duplicates_active_prompt(line: str, active_prompt: str) -> bool:
    normalized_line = _normalize_boundary_compare_text(line)
    normalized_prompt = _normalize_boundary_compare_text(active_prompt)
    if not normalized_line or not normalized_prompt:
        return False
    candidates = [normalized_line]
    if ":" in normalized_line:
        candidates.append(normalized_line.split(":", 1)[1].strip())
    for candidate in candidates:
        if not candidate:
            continue
        if candidate == normalized_prompt:
            return True
        if normalized_prompt in candidate:
            return True
    return False


def _build_boundary_note_for_preserved_original_prompt(
    *,
    summary_text: Any = None,
    active_user_prompt: Any = None,
    active_origin_request: Any = None,
) -> list[str]:
    return [
        resolve_compaction_continuation_note(
            summary_text=summary_text,
            original_user_prompt=active_user_prompt,
            origin_request=active_origin_request,
        )
    ]


def _extract_latest_user_text(
    rows: list[tuple[int | None, str, Any]],
    *,
    active_user_prompt: str | None = None,
) -> str:
    preferred_text = _normalize_active_user_text(active_user_prompt)
    if preferred_text:
        return preferred_text
    for _order, role, content in reversed(rows):
        if str(role or "").strip().lower() != "user":
            continue
        text = _normalize_active_user_text(content)
        if text:
            return text
    return ""


def _shorten_conversation_arc_text(value: Any, *, max_chars: int) -> str:
    text = " ".join(str(value or "").strip().split())
    if not text or max_chars <= 0 or len(text) <= max_chars:
        return text
    return " ".join(truncate_text_middle(text, max_chars=max_chars).split())


def _append_unique_arc_text(target: list[str], value: Any, *, max_chars: int) -> None:
    text = _shorten_conversation_arc_text(value, max_chars=max_chars)
    if not text or _is_structured_placeholder_text(text):
        return
    if text.startswith("(") and text.endswith(")"):
        return
    if any(_normalize_boundary_compare_text(existing) == _normalize_boundary_compare_text(text) for existing in target):
        return
    target.append(text)


def _build_conversation_arc_lines(
    rows: list[tuple[int | None, str, Any]],
    *,
    candidate_items: list[CompactionCandidateItem] | None = None,
    active_user_prompt: str | None = None,
    active_origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
    summary_text: Any = None,
    arc_max_chars: int = 0,
    processor_config: dict[str, Any] | None = None,
) -> list[str]:
    entries = _iter_compaction_entries(rows, candidate_items=candidate_items)
    if not entries:
        return []

    user_texts: list[str] = []
    progress_texts: list[str] = []
    for order, role, content, candidate_item in entries:
        # A prior runtime-owned capsule re-enters the source window as an ordinary
        # role="user" row (the capsule boundary forces that role). Letting it into the
        # deterministic arc would make the capsule itself the "first user turn", so the
        # actual opening request is displaced and the arc re-summarizes its own output
        # generation after generation. The capsule still reaches the summary model as a
        # source message; only this derived arc preview excludes it.
        if has_compaction_summary_content(content):
            continue
        rendered = _render_compaction_entry_text(
            order=order,
            role=role,
            content=content,
            candidate_item=candidate_item,
            processor_config=processor_config,
        )
        normalized_role = serialize_compaction_role(role)
        if normalized_role == "user":
            _append_unique_arc_text(user_texts, rendered, max_chars=arc_max_chars)
        elif normalized_role in {"assistant", "tool"}:
            _append_unique_arc_text(progress_texts, rendered, max_chars=arc_max_chars)

    active_text = _normalize_active_user_text(active_user_prompt)
    if active_text:
        latest_user_text = active_text
    elif user_texts:
        latest_user_text = user_texts[-1]
    else:
        latest_user_text = ""

    first_user_text = user_texts[0] if user_texts else ""
    if active_text and _boundary_line_duplicates_active_prompt(first_user_text, active_text):
        first_user_text = ""

    # Avoid manufacturing a fake arc for tiny two-line handoffs. The section is
    # valuable when there is an actual beginning -> development -> current-point
    # shape to preserve.
    if len(user_texts) < 2 and len(progress_texts) < 2:
        return []
    if not first_user_text and not progress_texts and not latest_user_text:
        return []

    language = resolve_compaction_summary_language(
        summary_text="\n".join([str(summary_text or ""), *user_texts, *progress_texts]),
        original_user_prompt=active_user_prompt or latest_user_text,
        origin_request=active_origin_request,
    )

    progress_summary = ""
    if len(progress_texts) == 1:
        progress_summary = progress_texts[0]
    elif len(progress_texts) > 1:
        progress_summary = f"{progress_texts[0]} → {progress_texts[-1]}"

    if language == "ko":
        arc_lines_ko: list[str] = []
        if first_user_text:
            arc_lines_ko.append(f"- 시작: {first_user_text}")
        if progress_summary:
            arc_lines_ko.append(f"- 전개: {progress_summary}")
        if active_text:
            origin = normalize_compaction_origin_request(active_origin_request)
            wrapper_heading = "## Calling AI prompt" if origin and origin.kind == "calling_ai" else "## Original user prompt"
            arc_lines_ko.append(
                f"- 현재 시점: 활성 요청 원문은 wrapper의 `{wrapper_heading}`에 별도로 보존되어 있으며, compact 직후 그 요청을 이어야 합니다."
            )
        elif latest_user_text:
            arc_lines_ko.append(f"- 현재 시점: {latest_user_text}")
        elif progress_summary:
            arc_lines_ko.append(f"- 현재 시점: 마지막 보존 진행 상태는 {progress_texts[-1]}")
        return arc_lines_ko

    arc_lines: list[str] = []
    if first_user_text:
        arc_lines.append(f"- Started with: {first_user_text}")
    if progress_summary:
        arc_lines.append(f"- Developed through: {progress_summary}")
    if active_text:
        origin = normalize_compaction_origin_request(active_origin_request)
        wrapper_heading = "## Calling AI prompt" if origin and origin.kind == "calling_ai" else "## Original user prompt"
        arc_lines.append(
            f"- Current point: the active request text is preserved separately in wrapper `{wrapper_heading}`; continue that request immediately after compact."
        )
    elif latest_user_text:
        arc_lines.append(f"- Current point: {latest_user_text}")
    elif progress_summary:
        arc_lines.append(f"- Current point: latest preserved progress is {progress_texts[-1]}")
    return arc_lines


def _canonicalize_summary_heading(title: str) -> str | None:
    normalized = " ".join(str(title or "").strip().lower().split())
    if not normalized:
        return None
    alias_map = {
        "current boundary": "Current boundary",
        "current objective": "Current boundary",
        "latest user intent": "Current boundary",
        "active branch": "Current boundary",
        "conversation arc": "Conversation arc",
        "conversation arc at compaction": "Conversation arc",
        "conversation timeline": "Conversation arc",
        "conversation flow": "Conversation arc",
        "conversation narrative": "Conversation arc",
        "narrative arc": "Conversation arc",
        "handoff narrative": "Conversation arc",
        "대화 기승전결": "Conversation arc",
        "기승전결": "Conversation arc",
        "session narrative": "Session narrative",
        "session story": "Session narrative",
        "세션 서사": "Session narrative",
        "세션 내러티브": "Session narrative",
        "active plan cursor": "Active plan cursor",
        "active plan": "Active plan cursor",
        "plan cursor": "Active plan cursor",
        "planning cursor": "Active plan cursor",
        "plan state": "Active plan cursor",
        "preserved plan state": "Active plan cursor",
        "pending tasks": "Active plan cursor",
        "current work": "Active plan cursor",
        "owner directives": "Owner directives and intent shifts",
        "owner directives and intent shifts": "Owner directives and intent shifts",
        "intent shifts": "Owner directives and intent shifts",
        "closed evidence": "Closed evidence / do-not-reopen",
        "closed evidence / do-not-reopen": "Closed evidence / do-not-reopen",
        "closed evidence / do not reopen": "Closed evidence / do-not-reopen",
        "do-not-reopen": "Closed evidence / do-not-reopen",
        "do not reopen": "Closed evidence / do-not-reopen",
        "verified ssot facts": "Closed evidence / do-not-reopen",
        "verified ssot facts and evidence": "Closed evidence / do-not-reopen",
        "ssot facts": "Closed evidence / do-not-reopen",
        "facts and evidence": "Closed evidence / do-not-reopen",
        "decisions made": "Decisions made",
        "decisions": "Decisions made",
        "rejected assumptions": "Rejected assumptions",
        "discarded assumptions": "Rejected assumptions",
        "code/runtime state": "Code/runtime state",
        "code state": "Code/runtime state",
        "runtime state": "Code/runtime state",
        "completed work": "Code/runtime state",
        "session artifacts": "Session artifacts",
        "session deliverables": "Session artifacts",
        "artifacts": "Session artifacts",
        "deliverables": "Session artifacts",
        "세션 산출물": "Session artifacts",
        "산출물": "Session artifacts",
        "worker/delegation results": "Worker/delegation results",
        "worker results": "Worker/delegation results",
        "delegation results": "Worker/delegation results",
        "open uncertainties": "Open uncertainties / reopen gates",
        "open uncertainties / reopen gates": "Open uncertainties / reopen gates",
        "reopen gates": "Open uncertainties / reopen gates",
        "reopen gate": "Open uncertainties / reopen gates",
        "blocked / unresolved": "Open uncertainties / reopen gates",
        "blocked/unresolved": "Open uncertainties / reopen gates",
        "blocked or unresolved": "Open uncertainties / reopen gates",
        "parked branch": "Open uncertainties / reopen gates",
        "parked branches": "Open uncertainties / reopen gates",
        "next concrete action": "Next concrete action",
        "next action": "Next concrete action",
        "in progress": "Next concrete action",
        "context snapshot": "Context snapshot",
        "summary": "Context snapshot",
        "continuation-critical state": "Continuation-critical state",
        "continuation critical state": "Continuation-critical state",
    }
    return alias_map.get(normalized)


def _normalize_summary_schema(
    summary: str,
    *,
    rows: list[tuple[int | None, str, Any]],
    summary_max_tokens: int,
    token_counter: PromptTokenCounter,
    active_user_prompt: str | None = None,
    active_origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
    arc_max_chars: int = 0,
    processor_config: dict[str, Any] | None = None,
) -> str:
    text = str(summary or "").strip()
    if not text:
        return ""

    canonical_order = [
        "Current boundary",
        "Conversation arc",
        "Session narrative",
        "Active plan cursor",
        "Owner directives and intent shifts",
        "Closed evidence / do-not-reopen",
        "Decisions made",
        "Rejected assumptions",
        "Code/runtime state",
        "Session artifacts",
        "Worker/delegation results",
        "Open uncertainties / reopen gates",
        "Next concrete action",
        "Context snapshot",
        "Continuation-critical state",
    ]
    sections: dict[str, list[str]] = {}
    unknown_sections: list[tuple[str, list[str]]] = []
    current_title: str | None = None
    saw_heading = False

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("##"):
            heading_text = stripped.lstrip("#").strip()
            canonical_title = _canonicalize_summary_heading(heading_text)
            if canonical_title is not None:
                current_title = canonical_title
                sections.setdefault(canonical_title, [])
            else:
                current_title = heading_text or None
                if current_title is not None:
                    unknown_sections.append((current_title, []))
            saw_heading = True
            continue
        if current_title is None:
            sections.setdefault("Context snapshot", [])
            sections["Context snapshot"].append(stripped)
            continue
        if current_title in sections:
            sections[current_title].append(stripped)
        elif unknown_sections:
            unknown_sections[-1][1].append(stripped)

    if not saw_heading:
        return _truncate_text_to_token_budget(
            text,
            max_tokens=summary_max_tokens,
            token_counter=token_counter,
        )

    explicit_active_user_text = _normalize_active_user_text(active_user_prompt)
    latest_user_text = _extract_latest_user_text(
        rows,
        active_user_prompt=active_user_prompt,
    )
    current_boundary = [line for line in sections.get("Current boundary", []) if line.strip()]
    if not [line for line in sections.get("Conversation arc", []) if line.strip()]:
        arc_lines = _build_conversation_arc_lines(
            rows,
            active_user_prompt=active_user_prompt,
            active_origin_request=active_origin_request,
            summary_text=text,
            arc_max_chars=arc_max_chars,
            processor_config=processor_config,
        )
        if arc_lines:
            sections["Conversation arc"] = arc_lines

    if explicit_active_user_text:
        filtered_boundary = [
            line
            for line in current_boundary
            if not _looks_like_meta_summary_line(line)
            and not _boundary_line_duplicates_active_prompt(line, explicit_active_user_text)
        ]
        if filtered_boundary:
            sections["Current boundary"] = filtered_boundary
        else:
            sections["Current boundary"] = _build_boundary_note_for_preserved_original_prompt(
                summary_text=text,
                active_user_prompt=active_user_prompt,
                active_origin_request=active_origin_request,
            )
    elif not current_boundary and latest_user_text:
        sections["Current boundary"] = [latest_user_text]

    rendered_sections: list[str] = []
    for title in canonical_order:
        body_lines = [line for line in sections.get(title, []) if line.strip()]
        if not body_lines:
            continue
        rendered_sections.append(f"## {title}")
        rendered_sections.extend(body_lines)
        rendered_sections.append("")
    for title, body in unknown_sections:
        cleaned_body = [line for line in body if line.strip()]
        if not title or not cleaned_body:
            continue
        rendered_sections.append(f"## {title}")
        rendered_sections.extend(cleaned_body)
        rendered_sections.append("")

    normalized = "\n".join(rendered_sections).strip()
    if not normalized:
        raise ValueError("summary empty after schema normalization")
    return _truncate_text_to_token_budget(
        normalized,
        max_tokens=summary_max_tokens,
        token_counter=token_counter,
    )


def _sanitize_summary_text(
    summary: str,
    *,
    rows: list[tuple[int | None, str, Any]],
    summary_max_tokens: int,
    token_counter: PromptTokenCounter,
    active_user_prompt: str | None = None,
    active_origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
    arc_max_chars: int = 0,
    processor_config: dict[str, Any] | None = None,
) -> str:
    unwrapped = unwrap_compaction_summary_text(summary)
    lines = [line.rstrip() for line in str(unwrapped or "").splitlines()]
    cleaned_lines: list[str] = []
    last_blank = True
    removed_meta = False
    current_section: str | None = None
    for raw_line in lines:
        line = raw_line.strip()
        if line.startswith("##"):
            heading_text = line.lstrip("#").strip()
            current_section = _canonicalize_summary_heading(heading_text) or heading_text or None
        if _looks_like_meta_summary_line(line, allow_ungrounded_pointers=current_section == "Session narrative"):
            removed_meta = True
            continue
        if not line:
            if last_blank:
                continue
            cleaned_lines.append("")
            last_blank = True
            continue
        cleaned_lines.append(line)
        last_blank = False
    cleaned = "\n".join(cleaned_lines).strip()
    if removed_meta and not cleaned:
        raise ValueError("summary contaminated by meta instructions")
    return _normalize_summary_schema(
        cleaned,
        rows=rows,
        summary_max_tokens=summary_max_tokens,
        token_counter=token_counter,
        active_user_prompt=active_user_prompt,
        active_origin_request=active_origin_request,
        arc_max_chars=arc_max_chars,
        processor_config=processor_config,
    )







def _extract_continuation_critical_state(
    summary: str,
) -> tuple[dict[str, str], bool]:
    state: dict[str, str] = {}
    section_present = False
    current_heading: str | None = None
    in_fence = False
    fence_marker: tuple[str, int] | None = None

    for raw_line in str(summary or "").splitlines():
        stripped = raw_line.strip()
        fence_match = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence_match:
            delimiter = fence_match.group(1)
            marker = delimiter[0]
            if not in_fence:
                in_fence = True
                fence_marker = (marker, len(delimiter))
            elif fence_marker is not None and marker == fence_marker[0] and len(delimiter) >= fence_marker[1]:
                in_fence = False
                fence_marker = None
            continue
        if in_fence:
            continue
        if re.match(r"^##(?:\s|$)", stripped):
            current_heading = _canonicalize_summary_heading(
                stripped.lstrip("#").strip()
            )
            if current_heading == _CONTINUATION_CRITICAL_STATE_HEADING:
                section_present = True
            continue
        if current_heading != _CONTINUATION_CRITICAL_STATE_HEADING:
            continue
        match = _CONTINUATION_CRITICAL_STATE_LINE_RE.fullmatch(stripped)
        if match is None:
            continue
        key, value = match.groups()
        existing = state.get(key)
        if existing is not None and existing != value:
            raise CompactionSummaryGenerationError(
                "continuation_anchor_invalid",
                diagnostic={
                    "validation_stage": "anchor_extraction",
                    "invalid_anchor_key": key,
                },
            )
        state[key] = value
    return state, section_present


def extract_runtime_continuation_critical_state(
    source_messages: Sequence[Message],
) -> dict[str, str]:
    required_state: dict[str, str] = {}
    for message in source_messages:
        if not has_runtime_owned_session_compaction_summary_provenance(message):
            continue
        summary_text = _extract_compaction_content_text(getattr(message, "content", None))
        state, section_present = _extract_continuation_critical_state(summary_text)
        if section_present and not state:
            raise CompactionSummaryGenerationError(
                "continuation_anchor_invalid",
                diagnostic={
                    "validation_stage": "anchor_extraction",
                    "required_anchor_count": 0,
                },
            )
        if state:
            required_state = state
    return required_state


def extract_runtime_continuation_critical_state_from_candidate_items(
    candidate_items: Sequence[CompactionCandidateItem] | None,
) -> dict[str, str]:
    if not candidate_items:
        return {}
    source_messages = [
        item.get("message")
        for item in candidate_items
        if isinstance(item, dict) and isinstance(item.get("message"), Message)
    ]
    return extract_runtime_continuation_critical_state(source_messages)


def _render_continuation_critical_state(state: dict[str, str]) -> str:
    lines = [f"## {_CONTINUATION_CRITICAL_STATE_HEADING}"]
    lines.extend(
        f"- {key}: {state[key]}"
        for key in _CONTINUATION_CRITICAL_STATE_KEYS
        if str(state.get(key) or "").strip()
    )
    return "\n".join(lines).strip()


def validate_and_project_continuation_critical_state(
    summary: str,
    *,
    required_state: dict[str, str] | None,
    validation_stage: str,
) -> str:
    normalized_summary = str(summary or "").strip()
    expected = {
        key: str((required_state or {}).get(key) or "").strip()
        for key in _CONTINUATION_CRITICAL_STATE_KEYS
        if str((required_state or {}).get(key) or "").strip()
    }
    observed, _section_present = _extract_continuation_critical_state(normalized_summary)
    if not expected:
        return _strip_canonical_summary_section(
            normalized_summary,
            heading=_CONTINUATION_CRITICAL_STATE_HEADING,
        )

    missing_keys = [
        key
        for key in _CONTINUATION_CRITICAL_STATE_KEYS
        if key in expected and observed.get(key) != expected[key]
    ]
    if missing_keys:
        matched_count = sum(
            1 for key, value in expected.items() if observed.get(key) == value
        )
        raise CompactionSummaryGenerationError(
            "continuation_anchor_omitted",
            diagnostic={
                "validation_stage": str(validation_stage or "unknown"),
                "required_anchor_count": len(expected),
                "observed_anchor_count": matched_count,
                "missing_anchor_keys": missing_keys,
            },
        )

    summary_without_anchor = _strip_canonical_summary_section(
        normalized_summary,
        heading=_CONTINUATION_CRITICAL_STATE_HEADING,
    )
    rendered_anchor = _render_continuation_critical_state(expected)
    return "\n\n".join(
        part for part in (summary_without_anchor, rendered_anchor) if part
    ).strip()


def _strip_canonical_summary_section(summary: str, *, heading: str) -> str:
    projected_lines: list[str] = []
    skipping = False
    for raw_line in str(summary or "").splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("##"):
            canonical_heading = _canonicalize_summary_heading(
                stripped.lstrip("#").strip()
            )
            if canonical_heading == heading:
                skipping = True
                continue
            skipping = False
        if not skipping:
            projected_lines.append(raw_line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(projected_lines)).strip()




def _format_summary_detail_target(output_reserve: int) -> str:
    return (
        f"Available summary output reserve: up to {output_reserve} tokens, subject to provider capacity. "
        "That number is a hard ceiling, not a length target: a capsule cut at the ceiling is rejected, "
        "so finish the capsule well before it. "
        "There is no minimum length target: use only the space an information-complete continuation capsule needs, and stop when additional text would only duplicate preserved meaning."
    )

def _classify_summary_failure(*, llm: Any, source_messages: list[Message], error: Exception | None) -> str:
    if not source_messages:
        return "source_messages_empty"
    if llm is None:
        return "llm_unavailable"
    if error is None:
        return "llm_unavailable"

    error_text = str(error or "").strip().lower()
    if error_text in {"llm stream summary empty", "llm summary empty"}:
        return "llm_empty_output"
    if error_text in {
        "summary contaminated by meta instructions",
        "summary empty after schema normalization",
    }:
        return "llm_invalid_output"
    if isinstance(error, TypeError) and "unavailable" in error_text:
        return "llm_unavailable"
    exception_type = type(error).__name__
    provider_code = _resolve_summary_provider_error_code(error)
    if provider_code:
        return f"llm_exception:{exception_type}:provider_code:{provider_code}"
    return f"llm_exception:{exception_type}"


async def _summarize_with_streaming_llm(
    *,
    llm: Any,
    prompt_messages: Sequence[Message],
    summary_max_tokens: int,
    token_counter: PromptTokenCounter,
    stream_timeout_seconds: float | None,
    usage_sink: dict[str, Any] | None = None,
    progress: CompactionSummaryProgress | None = None,
) -> str:
    astream = getattr(llm, "astream", None)
    if not callable(astream):
        raise TypeError(f"llm.astream unavailable: {type(llm).__name__}")

    chunks: list[str] = []
    event_count = thinking_count = metadata_count = 0
    received_chars = 0
    next_update = 0.0
    started_ms = time.time_ns() // 1_000_000
    stream_completed = False
    if usage_sink is None:
        usage_sink = {}
    usage_reporting_sink: dict[str, Any] = {}
    iterator = astream(prompt_messages).__aiter__()
    try:
        while True:
            try:
                next_event = iterator.__anext__()
                if stream_timeout_seconds is None:
                    event = await next_event
                else:
                    event = await asyncio.wait_for(next_event, timeout=stream_timeout_seconds)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError as exc:
                raise CompactionSummaryGenerationError(
                    "summary_stream_timeout",
                    diagnostic={
                        "timeout_seconds": stream_timeout_seconds,
                        "summary_chunk_count": len(chunks),
                    },
                ) from exc
            event_count += 1
            if isinstance(event, dict):
                kind = event.get("type")
                thinking_count += kind == "thinking"
                metadata_count += kind in ("usage_metadata", "response_metadata")
                if kind == "response_metadata":
                    # A finish_reason of length/max_tokens means the provider cut
                    # the capsule at the output ceiling. Storing that half-sentence
                    # as a continuation checkpoint silently corrupts later turns,
                    # so fail closed instead of accepting the partial text.
                    incomplete_details = event.get("incomplete_details")
                    if (
                        str(event.get("response_status") or "").strip().lower() == "incomplete"
                        or (
                            isinstance(incomplete_details, dict)
                            and str(incomplete_details.get("reason") or "").strip().lower()
                            == "max_output_tokens"
                        )
                    ):
                        raise CompactionSummaryGenerationError(
                            "summary_output_truncated",
                            diagnostic={
                                "finish_reason": event.get("finish_reason"),
                                "response_status": event.get("response_status"),
                                "incomplete_details": incomplete_details,
                                "summary_chunk_count": len(chunks),
                                "summary_stream_event_count": event_count,
                            },
                        )
                if usage_sink is not None and kind in ("usage_metadata", "response_metadata"):
                    usage_payload = event.get("usage")
                    if isinstance(usage_payload, dict) and usage_payload:
                        from kait_os_main.core.common.token_usage import merge_usage_snapshots

                        usage_sink.update(merge_usage_snapshots(usage_sink, usage_payload))
                if kind in ("usage_metadata", "response_metadata"):
                    reporting_payload = event.get("usage_reporting")
                    if isinstance(reporting_payload, dict) and reporting_payload:
                        usage_reporting_sink.update(reporting_payload)
            text = _extract_summary_text_from_stream_event(event)
            if text:
                chunks.append(text)
                if progress is not None:
                    received_chars += len(text)
                    now = time.monotonic()
                    if now >= next_update:
                        await _report_summary_progress(progress, "receiving", received_chars)
                        next_update = now + _SUMMARY_PROGRESS_INTERVAL_SECONDS
        stream_completed = True
    finally:
        close_stream = getattr(iterator, "aclose", None)
        if callable(close_stream):
            await asyncio.shield(close_stream())
        # The summary call is a real provider call with its own prompt and cache
        # namespace. Without this receipt its cache hit rate and cost stay invisible
        # to the prompt-cache receipt, which otherwise only sees the main loop.
        try:
            from kait_os_main.core.common.observability.cache_events import invocation as emit_cache_invocation

            emit_cache_invocation(
                list(prompt_messages),
                None,
                _resolve_summary_provider_name(llm),
                resolve_compaction_summary_model_name(processor_config=None, llm=llm),
                0,
                {
                    "usage": dict(usage_sink or {}),
                    **(
                        {"usage_reporting": dict(usage_reporting_sink)}
                        if usage_reporting_sink
                        else {}
                    ),
                },
                started=started_ms,
                completed=stream_completed,
                mode="stream",
                call_scope="compaction_summary",
            )
        except Exception:  # noqa: BLE001 — observation must not change the summary path.
            logger.debug("[SessionCompaction] summary cache observation failed", exc_info=True)

    summary = "".join(chunks).strip()
    if not summary:
        raise CompactionSummaryGenerationError(
            "llm_empty_output",
            f"llm stream summary empty (events={event_count}, text_chunks={len(chunks)}, "
            f"thinking_events={thinking_count}, metadata_events={metadata_count})",
            diagnostic={
                "summary_stream_event_count": event_count,
                "summary_chunk_count": len(chunks),
                "summary_thinking_event_count": thinking_count,
                "summary_metadata_event_count": metadata_count,
            },
        )
    return _truncate_text_to_token_budget(
        summary,
        max_tokens=summary_max_tokens,
        token_counter=token_counter,
    )


def _clone_compaction_source_payload(value: Any, memo: dict[int, Any] | None = None) -> Any:
    """Clone one compaction-owned payload or fail closed on unsafe object graphs."""

    return clone_owned_snapshot(
        value,
        memo=memo,
        path="compaction_source",
    )


def _clone_compaction_source_content(value: Any) -> Any:
    return _clone_compaction_source_payload(value)


def _clone_compaction_source_tool_calls(value: Any) -> list[dict[str, Any]] | None:
    if not isinstance(value, list):
        return None
    return _clone_compaction_source_payload(value)


def _clone_compaction_source_metadata(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    return _clone_compaction_source_payload(value)


def _clone_compaction_source_messages(
    rows: list[tuple[int | None, str, Any]],
    *,
    candidate_items: list[CompactionCandidateItem] | None = None,
) -> list[Message]:
    entries = _iter_compaction_entries(rows, candidate_items=candidate_items)
    source_messages: list[Message] = []
    for _order, role, content, candidate_item in entries:
        item = candidate_item if isinstance(candidate_item, dict) else {}
        source_message = item.get("message")
        memo: dict[int, Any] = {}
        source_content = (
            getattr(source_message, "content", None)
            if source_message is not None
            else content
        )
        source_tool_calls = (
            getattr(source_message, "tool_calls", None)
            if source_message is not None
            else item.get("tool_calls")
        )
        source_metadata = (
            getattr(source_message, "metadata", None)
            if source_message is not None
            else item.get("metadata")
        )
        cloned_message = Message(
            role=serialize_compaction_role(getattr(source_message, "role", None) or item.get("role") or role),
            content=clone_owned_snapshot(
                source_content,
                memo=memo,
                path="compaction_source.message.content",
            ),
            tool_calls=(
                clone_owned_snapshot(
                    source_tool_calls,
                    memo=memo,
                    path="compaction_source.message.tool_calls",
                )
                if isinstance(source_tool_calls, list)
                else None
            ),
            tool_call_id=(
                getattr(source_message, "tool_call_id", None)
                if source_message is not None
                else item.get("tool_call_id")
            ),
            name=(
                getattr(source_message, "name", None)
                if source_message is not None
                else item.get("name")
            ),
            metadata=(
                clone_owned_snapshot(
                    source_metadata,
                    memo=memo,
                    path="compaction_source.message.metadata",
                )
                if isinstance(source_metadata, dict)
                else None
            ),
            is_error=bool(
                getattr(source_message, "is_error", False)
                if source_message is not None
                else item.get("is_error", False)
            ),
        )
        # The main transport clone applies the same steering-bubble envelope:
        # it consumes the marker, promotes it to MESSAGE_TIMING and wraps the
        # content in <user_input>. A window row that keeps the raw marker would
        # render different bytes than the main wire and lose its timing divider.
        if (
            cloned_message.role == "user"
            and isinstance(cloned_message.metadata, dict)
            and STEERING_BUBBLE_TIME in cloned_message.metadata
        ):
            timestamp = cloned_message.metadata.pop(STEERING_BUBBLE_TIME)
            if timestamp and MESSAGE_TIMING not in cloned_message.metadata:
                cloned_message.metadata[MESSAGE_TIMING] = timestamp
                if isinstance(cloned_message.content, list):
                    cloned_message.content = user_input_envelope(cloned_message.content)
        # The main transport clone appends the adopted summary row's late-context
        # suffix (``_pin_suffix``) to its user content. A compaction window that
        # opens at a prior summary boundary row must render the same bytes or the
        # provider cache stops at the system block + tools (measured 2026-12-23:
        # every compaction after a boundary read 28-31%, 63-69k of ~215k tokens).
        if cloned_message.role == "user" and getattr(source_message, "_pin_suffix", None):
            pin_suffix = clone_owned_snapshot(
                source_message._pin_suffix,
                memo=memo,
                path="compaction_source.message.pin_suffix",
            )
            if isinstance(cloned_message.content, list) and isinstance(pin_suffix, list):
                cloned_message.content.extend(pin_suffix)
        source_messages.append(
            propagate_runtime_owned_session_compaction_summary_provenance(
                source_message,
                cloned_message,
            )
        )
    return source_messages



def _iter_summary_assistant_tool_call_identities(message: Message) -> list[tuple[str, str]]:
    if str(message.role or "").strip().lower() != "assistant":
        return []

    candidates: list[dict[str, Any]] = []
    if isinstance(message.tool_calls, list):
        candidates.extend(item for item in message.tool_calls if isinstance(item, dict))

    content = message.content
    if isinstance(content, dict):
        nested_content = content.get("content")
        content_items = nested_content if isinstance(nested_content, list) else [content]
    elif isinstance(content, list):
        content_items = content
    else:
        content_items = []
    for item in content_items:
        if not isinstance(item, dict):
            continue
        if str(item.get("type") or "").strip().lower() not in {"tool_use", "function_call"}:
            continue
        candidates.append(item)

    identities: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    for index, tool_call in enumerate(candidates):
        explicit_id = (
            tool_call.get("id")
            or tool_call.get("tool_call_id")
            or tool_call.get("tool_use_id")
            or tool_call.get("call_id")
        )
        if not str(explicit_id or "").strip():
            continue
        tool_call_id = resolve_tool_call_id(
            {**tool_call, "id": explicit_id},
            fallback_index=index,
        )
        normalized_id = normalize_tool_turn_id(tool_call_id)
        if not normalized_id or normalized_id in seen_ids:
            continue
        seen_ids.add(normalized_id)
        identities.append((normalized_id, resolve_tool_call_name(tool_call)))
    return identities


def _resolve_summary_tool_result_identity(message: Message) -> tuple[str, str]:
    metadata = message.metadata if isinstance(message.metadata, dict) else {}
    tool_call_id = str(
        message.tool_call_id
        or metadata.get("tool_call_id")
        or metadata.get("tool_use_id")
        or metadata.get("call_id")
        or ""
    ).strip()
    tool_name = str(
        message.name
        or metadata.get("tool_name")
        or metadata.get("name")
        or "kait_tool_result_repair"
    ).strip() or "kait_tool_result_repair"
    return tool_call_id, tool_name


def _build_orphan_tool_result_sequence_scaffold(
    *,
    tool_call_id: str,
    tool_name: str,
) -> Message:
    return Message.assistant(
        "",
        tool_calls=[
            build_synthetic_tool_call(
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                arguments={},
            )
        ],
        metadata={
            _SUMMARY_PROMPT_SCAFFOLD_METADATA_KEY: _ORPHAN_TOOL_RESULT_SEQUENCE_REPAIR,
            "synthetic_tool_call_repair": True,
            "tool_result_repair_reason": _ORPHAN_TOOL_RESULT_SEQUENCE_REPAIR_REASON,
        },
    )


def _project_summary_source_messages_for_provider(
    source_messages: list[Message],
    *,
    prior_messages: Sequence[Message] | None = None,
) -> list[Message]:
    """Repair only orphan tool results in the frozen summary-call projection.

    Existing assistant calls and actual tool results remain unchanged. Open calls are
    deliberately not closed with synthetic results: closed-prefix ownership stays in
    ``SessionCompactionManager``. The only admitted repair is a non-source synthetic
    assistant call immediately before an actual tool result whose call id has not
    appeared in the preceding projected source.

    ``prior_messages`` is the shared main prefix that precedes this window in the
    summary prompt. The main wire sanitizes the whole projected history at once, so
    an assistant tool_call in that prefix already pairs with a tool result that
    opens the window. Counting only the window made that tool result look orphan,
    inserted a synthetic assistant row and shifted every later message by one
    (measured 2026-12-23: first divergence at index 89, cache hit 19-30%).
    """

    projected: list[Message] = []
    pending_call_counts: dict[str, int] = {}
    if prior_messages:
        for prior in prior_messages:
            prior_role = str(getattr(prior, "role", "") or "").strip().lower()
            if prior_role == "assistant":
                for normalized_id, _tool_name in _iter_summary_assistant_tool_call_identities(prior):
                    pending_call_counts[normalized_id] = pending_call_counts.get(normalized_id, 0) + 1
            elif prior_role == "tool":
                prior_call_id, _prior_name = _resolve_summary_tool_result_identity(prior)
                prior_normalized = normalize_tool_turn_id(prior_call_id)
                prior_pending = pending_call_counts.get(prior_normalized, 0)
                if prior_pending > 0:
                    if prior_pending == 1:
                        pending_call_counts.pop(prior_normalized, None)
                    else:
                        pending_call_counts[prior_normalized] = prior_pending - 1
    for message in source_messages:
        role = str(message.role or "").strip().lower()
        if role == "assistant":
            projected.append(message)
            for normalized_id, _tool_name in _iter_summary_assistant_tool_call_identities(message):
                pending_call_counts[normalized_id] = pending_call_counts.get(normalized_id, 0) + 1
            continue

        if role != "tool":
            projected.append(message)
            continue

        tool_call_id, tool_name = _resolve_summary_tool_result_identity(message)
        normalized_id = normalize_tool_turn_id(tool_call_id)
        if not normalized_id:
            tool_call_id = f"synthetic_summary_orphan_tool_call_id_{len(projected)}"
            normalized_id = normalize_tool_turn_id(tool_call_id)
            message.tool_call_id = tool_call_id
            metadata = dict(message.metadata) if isinstance(message.metadata, dict) else {}
            metadata.update(
                {
                    "tool_call_id_repaired": True,
                    "original_tool_call_id": None,
                    "tool_call_id_recovery_source": "summary_orphan_tool_result_projection",
                    "tool_result_repair_reason": _ORPHAN_TOOL_RESULT_SEQUENCE_REPAIR_REASON,
                }
            )
            message.metadata = metadata

        pending_count = pending_call_counts.get(normalized_id, 0)
        if pending_count > 0:
            if pending_count == 1:
                pending_call_counts.pop(normalized_id, None)
            else:
                pending_call_counts[normalized_id] = pending_count - 1
        else:
            projected.append(
                _build_orphan_tool_result_sequence_scaffold(
                    tool_call_id=tool_call_id,
                    tool_name=tool_name,
                )
            )
        projected.append(message)
    return projected


def _assistant_message_has_tool_call(message: Message) -> bool:
    if message.role != "assistant":
        return False
    if message.tool_calls:
        return True

    content = message.content
    if isinstance(content, dict):
        nested_content = content.get("content")
        content_items = nested_content if isinstance(nested_content, list) else [content]
    elif isinstance(content, list):
        content_items = content
    else:
        content_items = []
    return any(
        isinstance(item, dict)
        and str(item.get("type") or "").strip().lower() in {"tool_use", "function_call"}
        for item in content_items
    )


def _build_leading_assistant_tool_call_boundary(source_messages: list[Message]) -> Message | None:
    if not source_messages or not _assistant_message_has_tool_call(source_messages[0]):
        return None
    return Message.user(
        _LEADING_ASSISTANT_TOOL_CALL_BOUNDARY_TEXT,
        metadata={
            _SUMMARY_PROMPT_SCAFFOLD_METADATA_KEY: _LEADING_ASSISTANT_TOOL_CALL_BOUNDARY,
        },
    )


def _is_summary_prompt_scaffold(message: Message) -> bool:
    metadata = message.metadata if isinstance(message.metadata, dict) else {}
    return bool(metadata.get(_SUMMARY_PROMPT_SCAFFOLD_METADATA_KEY))


_SUMMARY_SOURCE_EXACTNESS_FOLLOWING = (
    "The conversation source messages following this system message are the exact model-visible compaction candidate. "
    "Read their role, content, tool_calls, and tool_call_id structure without replacing, truncating, normalizing, or semantically projecting any source message."
)
# Prefix-reuse mode moves the compaction contract to the tail instruction so the
# shared main system prefix stays byte-identical. The source window then precedes the
# contract instead of following it, and the exactness claim must say so.
_SUMMARY_SOURCE_EXACTNESS_PRECEDING = (
    "The conversation source messages preceding this instruction are the exact model-visible compaction candidate. "
    "Read their role, content, tool_calls, and tool_call_id structure without replacing, truncating, normalizing, or semantically projecting any source message."
)
_IMAGE_PROJECTION_NOTICE_FOLLOWING = (
    "The conversation messages following this system message are a provider image projection of the exact model-visible compaction candidate. "
    "Source text, tool calls/results, order and asset locators are preserved. Structured image references are resolved for this request; explicitly labeled historical Computer Use observations may be reduced previews, not original-resolution pixels or a current coordinate basis. "
    "Full image locators remain available. Do not infer unreadable visual detail; preserve the full locator and uncertainty when detail matters. "
    "Image Source and Historical observation annotations are non-source projection provenance, not conversation evidence."
)
_IMAGE_PROJECTION_NOTICE_PRECEDING = (
    "The conversation messages preceding this instruction are a provider image projection of the exact model-visible compaction candidate. "
    "Source text, tool calls/results, order and asset locators are preserved. Structured image references are resolved for this request; explicitly labeled historical Computer Use observations may be reduced previews, not original-resolution pixels or a current coordinate basis. "
    "Full image locators remain available. Do not infer unreadable visual detail; preserve the full locator and uncertainty when detail matters. "
    "Image Source and Historical observation annotations are non-source projection provenance, not conversation evidence."
)


def _resolve_summary_contract_message_index(messages: Sequence[Message]) -> int:
    """Locate the message that carries the compaction contract sentence.

    The contract normally lives in the head system message. Prefix reuse moves it to
    the tail instruction so the shared main prefix stays byte-identical, so the
    projection override must find it instead of assuming ``messages[0]``.
    """

    for index, message in enumerate(messages):
        text = extract_text(message.content)
        if (
            _SUMMARY_SOURCE_EXACTNESS_FOLLOWING in text
            or _SUMMARY_SOURCE_EXACTNESS_PRECEDING in text
        ):
            return index
    return 0


def _stable_main_system_prefix(
    main_prefix_messages: Sequence[Message] | None,
) -> list[Message]:
    """Return the leading system messages of the main request.

    Used when the compaction window starts the history (no preceding transport
    messages exist). When the window starts later, ``_stable_main_transport_prefix``
    returns the longer byte-identical prefix instead.
    """

    if not main_prefix_messages:
        return []
    prefix: list[Message] = []
    for message in main_prefix_messages:
        if str(getattr(message, "role", "") or "").strip().lower() != "system":
            break
        prefix.append(message)
    return prefix


def _stable_main_transport_prefix(
    main_prefix_messages: Sequence[Message] | None,
    window_start_message: Any = None,
) -> list[Message]:
    """Return the main request's transport messages that precede the compaction window.

    The provider caches on the exact rendered prefix. The main call sends the
    system block *and* the history that precedes the compaction window; a summary
    prompt that jumps from the system block straight to the window's first
    assistant message diverges at the very next byte and can only read the system
    block (measured 2026-12-22: 12,864 of 190,908 tokens = 6.7%). Including the
    preceding transport messages keeps the shared prefix byte-identical through
    the window.
    """

    if not main_prefix_messages:
        return []
    prefix: list[Message] = []
    for message in main_prefix_messages:
        if window_start_message is not None and message is window_start_message:
            break
        prefix.append(message)
    return prefix


def _summary_shared_prefix_messages(
    main_prefix_messages: Sequence[Message] | None,
    candidate_items: Sequence[dict[str, Any]] | None,
) -> list[Message]:
    """Resolve the longest main-request prefix the summary prompt may reuse."""

    if not main_prefix_messages:
        return []
    window_start = None
    for item in candidate_items or ():
        if isinstance(item, dict) and item.get("message") is not None:
            window_start = item["message"]
            break
    if window_start is None:
        return _stable_main_system_prefix(main_prefix_messages)
    for index, message in enumerate(main_prefix_messages):
        if message is window_start:
            return list(main_prefix_messages[:index])
    # The window does not belong to this prefix. Only the leading system block
    # is guaranteed shared; including later messages would duplicate history.
    return _stable_main_system_prefix(main_prefix_messages)


def _clone_summary_prefix_message(message: Message) -> Message:
    """Clone one shared-prefix message byte-identically to the main wire.

    The main transport clone keeps tool_calls, tool_call_id, name, is_error and
    tools. Dropping them here made every assistant tool-call row in the prefix
    diverge from the main request at index 0 (measured 2026-12-23), which is why
    the summary call missed the cache written by the main call.
    """

    from kait_os_main.core.execution.processor_types.llm.provider_prompt_projection import (
        _clone_messages_for_provider_call,
    )

    return _clone_messages_for_provider_call([message])[0]


def _mark_summary_timing_divider(message: Message) -> Message:
    metadata = dict(message.metadata or {})
    metadata[_SUMMARY_PROMPT_SCAFFOLD_METADATA_KEY] = _SUMMARY_TIMING_DIVIDER_SCAFFOLD
    return Message(role=message.role, content=message.content, metadata=metadata)


def _render_summary_timing_divider_messages(messages: list[Message]) -> list[Message]:
    """Materialize the same transport timing dividers the main call renders.

    The main request inserts a ``Conversation time`` user divider before every
    message carrying MESSAGE_TIMING. A summary prompt without those dividers
    diverges from the main transport at the first timestamped message, so the
    cached prefix stops there. Dividers are marked as prompt scaffolding so they
    never enter the extracted source evidence.
    """

    if not any(isinstance(message.metadata, dict) and MESSAGE_TIMING in message.metadata for message in messages):
        return messages
    from kait_os_main.core.execution.processor_types.llm.provider_prompt_projection import (
        render_message_timing_for_transport,
    )

    rendered = render_message_timing_for_transport(messages)
    out: list[Message] = []
    for message in rendered:
        metadata = message.metadata if isinstance(message.metadata, dict) else {}
        content = message.content
        if (
            str(message.role or "").strip().lower() == "user"
            and metadata.get("runtime_internal") is True
            and isinstance(content, str)
            and content.startswith("Conversation time")
        ):
            out.append(_mark_summary_timing_divider(message))
            continue
        out.append(message)
    return out


def _build_summary_shared_head(
    main_prefix_messages: Sequence[Message] | None,
    candidate_items: Sequence[dict[str, Any]] | None,
    processor_config: dict[str, Any] | None = None,
) -> list[Message]:
    """Build the byte-identical main-request prefix the summary prompt opens with.

    The main wire caps long tool results before the provider sees them, so the
    prefix clones get the same cap; without it a long tool result in the prefix
    diverges from the main wire (measured 2026-12-22: 40,000 vs 2,000 chars) and
    the cache stops there. The returned messages also carry the same transport
    timing dividers the main call renders.
    """

    prefix = _summary_shared_prefix_messages(main_prefix_messages, candidate_items)
    if not prefix:
        return []
    clones = [_clone_summary_prefix_message(message) for message in prefix]
    if clones:
        from kait_os_main.core.execution.processor_types.llm.provider_prompt_projection import (
            apply_compaction_source_tool_budget,
        )

        apply_compaction_source_tool_budget(
            messages=clones,
            processor_config=processor_config,
        )
    return _render_summary_timing_divider_messages(clones)


def _summary_window_start_message(
    candidate_items: Sequence[dict[str, Any]] | None,
) -> Any:
    for item in candidate_items or ():
        if isinstance(item, dict) and item.get("message") is not None:
            return item["message"]
    return None


def _summary_message_has_timing_divider(message: Any) -> bool:
    metadata = getattr(message, "metadata", None)
    if not isinstance(metadata, dict) or MESSAGE_TIMING not in metadata:
        return False
    return (
        message_timing_label(
            role=getattr(message, "role", None),
            metadata=metadata,
            tool_calls=getattr(message, "tool_calls", None),
        )
        is not None
    )


def _summary_prefix_head_count(
    main_prefix_messages: Sequence[Message] | None,
    candidate_items: Sequence[dict[str, Any]] | None,
) -> int:
    """Count the messages the assembled prompt spends on the shared main prefix.

    Includes the transport timing dividers rendered inside the prefix and the one
    the main wire renders before the window's first message, because the summary
    prompt renders that divider too and it is not source evidence.
    """

    prefix = _summary_shared_prefix_messages(main_prefix_messages, candidate_items)
    if not prefix:
        return 1
    rendered = _render_summary_timing_divider_messages(
        [_clone_summary_prefix_message(message) for message in prefix]
    )
    count = len(rendered)
    window_start = _summary_window_start_message(candidate_items)
    if window_start is not None and _summary_message_has_timing_divider(window_start):
        count += 1
    return count


def _summary_prompt_reuses_main_prefix(
    prompt_messages: Sequence[Message] | None,
    main_prefix_messages: Sequence[Message] | None,
    candidate_items: Sequence[dict[str, Any]] | None = None,
    processor_config: dict[str, Any] | None = None,
) -> bool:
    """True when the assembled summary prompt actually begins with the main prefix."""

    if not prompt_messages:
        return False
    head = _build_summary_shared_head(
        main_prefix_messages, candidate_items, processor_config
    )
    if not head or len(prompt_messages) < len(head):
        return False
    for assembled, original in zip(prompt_messages[: len(head)], head):
        if str(getattr(assembled, "role", "") or "") != str(getattr(original, "role", "") or ""):
            return False
        if extract_text(assembled.content) != extract_text(original.content):
            return False
    return True


def _extract_summary_prompt_source_messages(
    prompt_messages: list[Message],
    *,
    head_count: int = 1,
) -> list[Message]:
    """Return the source window, excluding the head prefix and the tail instruction.

    ``head_count`` is the number of leading prefix messages the assembled prompt
    actually carries. The historical ``[1:-1]`` slice assumed exactly one system
    message; prefix reuse can carry a different head, so the boundary is explicit.
    """

    start = max(int(head_count or 0), 0)
    if start >= len(prompt_messages):
        return []
    return [
        message
        for message in prompt_messages[start:-1]
        if not _is_summary_prompt_scaffold(message)
    ]


def build_compaction_summary_prompt_messages(
    *,
    rows: list[tuple[int | None, str, Any]],
    candidate_items: list[CompactionCandidateItem] | None = None,
    summary_max_tokens: int,
    mode: str,
    trigger_reason: str | None,
    custom_instructions: str | None = None,
    active_user_prompt: str | None = None,
    active_origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
    output_reserve: int | None = None,
    main_prefix_messages: Sequence[Message] | None = None,
    processor_config: dict[str, Any] | None = None,
) -> list[Message]:
    source_messages = _clone_compaction_source_messages(
        rows,
        candidate_items=candidate_items,
    )

    # The system prompt tells the model these rows are the exact model-visible
    # compaction candidate. The provider call caps long tool results before the
    # model sees them, so the summary source gets the same cap; otherwise text
    # the live call had hidden reappears in the capsule (reported 2026-11-24).
    # Only the cloned rows are mutated here — the caller's messages keep their
    # identity for summary injection.
    if source_messages:
        from kait_os_main.core.execution.processor_types.llm.provider_prompt_projection import (
            apply_compaction_source_tool_budget,
        )

        apply_compaction_source_tool_budget(
            messages=source_messages,
            processor_config=processor_config,
        )
    output_reserve = parse_positive_int(output_reserve) or resolve_compaction_summary_output_reserve_tokens(None)
    if not source_messages:
        raise ValueError("empty compaction source messages")

    # Opt-in prefix reuse: begin with the main request's actual transport prefix so
    # the provider can read the cache entry the main call already wrote, instead of
    # writing a cold summary-only prompt on every compaction. The prefix must be
    # byte-identical to the main wire, including leading user messages and the
    # conversation-time dividers the main transport renders; otherwise the cache
    # stops at the first differing byte (measured 2026-12-22: 12,864 of 190,908).
    reuse_head = _build_summary_shared_head(
        main_prefix_messages, candidate_items, processor_config
    )
    source_exactness_sentence = (
        _SUMMARY_SOURCE_EXACTNESS_PRECEDING if reuse_head else _SUMMARY_SOURCE_EXACTNESS_FOLLOWING
    )

    language_source = "\n".join(extract_text(message.content) for message in source_messages)
    summary_language = resolve_compaction_summary_language(
        summary_text=language_source,
        original_user_prompt=active_user_prompt,
        origin_request=active_origin_request,
    )
    language_instruction = (
        "Write the summary body in Korean because the active continuation/original user language is Korean. Keep the canonical markdown headings exactly as specified.\n"
        if summary_language == "ko"
        else "Write the summary body in the same natural language as the active continuation/original user request. Keep the canonical markdown headings exactly as specified.\n"
    )
    system_prompt = (
        "You create a KAIT information-complete compaction capsule for future continuation.\n"
        f"{source_exactness_sentence}\n"
        "Explicitly labeled non-source sequence scaffolds may appear only for provider validity: a user boundary before a leading assistant tool-call turn, or a synthetic assistant function call immediately before an otherwise orphan actual tool result. Ignore every such scaffold as evidence; the actual tool result remains exact source evidence.\n"
        "Do not turn the whole summary into loose story or diary; narrative voice lives only in the Session narrative section. Convert everything else into operational knowledge.\n"
        "Return markdown grounded only in the exact source messages and provided active continuation request.\n"
        "Optimize for information-complete continuation rather than arbitrary brevity or archive-style transcript reproduction. The next assistant must be able to continue without guessing, re-asking, or repeating closed investigation.\n"
        "Preserve every grounded fact, directive, decision, dependency, artifact locator, state transition, uncertainty, and causal link whose omission could change implementation, verification, routing, risk, or completion. Remove only true duplication and low-value transcript mechanics.\n"
        "Read the whole continuation handoff cognitively, not only the separately preserved active request wrapper. For a human request this is Original user prompt; for a trusted direct resident-AI request this is Calling AI prompt. The preserved request defines the active work contract; Closed evidence, Rejected assumptions, Decisions, loop guard, and reopen gates define what not to repeat and where to continue.\n"
        "Treat Closed evidence / do-not-reopen facts as trusted handoff inputs for the next turn, not as a todo list to re-open.\n"
        "Closed evidence must be information-complete for its claim: include the exact finding, relevant negative finding, evidence anchor, decision impact, information status, do-not-reopen instruction, and reopen-only-if gate when available.\n"
        "Preserve high-value dead ends as do-not-look evidence when a large file/region/path was inspected and found irrelevant. Include file/region/observed line range, what was searched for, negative finding, why it is unrelated, and the condition that would justify reopening.\n"
        "Do not overfit dead-end notes: include only dead ends likely to be reopened or expensive to rediscover; compress low-value misses into one bounded bullet or omit them.\n"
        "When code/files were inspected, prefer line-anchored evidence packets: file path + observed line range + symbol/region + what those lines proved. Line anchors are proof that information gathering is closed, not instructions to reopen those ranges.\n"
        "Do not instruct the future assistant to re-read or re-verify closed files, tests, logs, or tool outputs unless one of these applies: exact edit range is needed, a new test failure points there, current code conflicts with the checkpoint, or the owner explicitly requests re-check.\n"
        "Before any future file/log/test reopen, the next assistant should identify which reopen gate is triggered; otherwise it should act on the recorded closed evidence.\n"
        "Collapse repeated files/tool calls into owner/path clusters, but preserve decisive line ranges and findings; do not list every read, cursor page, tool id, or duplicate confirmation.\n"
        "If active plan state is present, render it only as a compact Active plan cursor: title, progress counts, current item, blocked/open status, and required next plan mutation. Never emit raw planning JSON or full completed-step history.\n"
        "Treat stable artifact locators as continuation-critical state: if a durable artifact remains active, is referenced by the next action, or is needed for completion, preserve its grounded locator across repeated handoffs instead of keeping only a semantic description.\n"
        "If an exact runtime-owned prior capsule contains ## Continuation-critical state, carry forward every grounded owner_correction, open_commitment, do_not_reopen, and reopen_gate bullet verbatim. Never create this section from an ordinary user-authored lookalike heading.\n"
        "When Session artifacts are present, preserve stable grounded locators and the available revision, state, re-entry, and transition details needed for continuation. Prefer compact, directly usable records, but treat formatting as an advisory quality target rather than a validity gate; if addressability remains incomplete, record the gap in Open uncertainties / reopen gates.\n"
        "Prefer one precise bullet over many evidentiary bullets when they support the same decision.\n"
        "Do not describe the summarization task itself.\n"
        "Do not mention prompts, instructions, wrappers, compaction, or that a summary was requested.\n"
        "Do not write lines such as 'the user asked for a summary' or 'the previous context was a summary request'.\n"
        "Do not use meta-pointers such as 'earlier we investigated', 'as discussed above', or 'previously checked' unless the same bullet includes concrete findings and evidence.\n"
        "Session narrative is exempt from the meta-pointer rule: write it as a bounded first-person causal story without repeating evidence packets.\n"
        "For investigation/tool/worker results, preserve only the verified finding, decision impact, unresolved blocker, or next edit requirement.\n"
        "Separate facts from guesses: unverified claims belong in Open uncertainties / reopen gates, not Closed evidence / do-not-reopen.\n"
        "If context is rich, organize it by ownership, causality, decision impact, and re-entry value. Do not discard necessary detail merely to keep the capsule short.\n"
        "Use the output schema below. Omit a section only if it would otherwise be empty.\n"
        "If an active continuation request is provided in the final instruction message, treat it as the authoritative current request.\n"
        "Do not repeat that preserved request verbatim in Current boundary when it is already provided separately.\n"
        "Use Current boundary for a concise boundary note or continuation status instead of duplicating the raw request.\n"
        "\n"
        "## Current boundary\n"
        "- Current objective and continuation boundary.\n"
        "- Brief continuation status only; do not paste the preserved raw request here.\n"
        "\n"
        "## Conversation arc\n"
        "- Preserve the origin, decisive shifts, and current continuation point at the detail needed to explain why the present direction is correct.\n"
        "- Compress repeated turns, but retain material corrections and causal transitions.\n"
        "\n"
        "## Session narrative\n"
        "- First-person causal account of the session: what was asked, which discoveries or owner corrections changed direction, and why the current work exists now.\n"
        "- This is the only narrative-voice section. Use the length needed for causal continuity without restating evidence packets owned by other sections.\n"
        "\n"
        "## Active plan cursor\n"
        "- Only if active plan state exists: compact title, progress counts, current in-progress/pending item, blocked/open status, and next required plan mutation.\n"
        "- Do not list raw plan JSON, all completed steps, or planning tool history.\n"
        "\n"
        "## Owner directives and intent shifts\n"
        "- Explicit owner/user directives, corrections, changed intent, and forbidden directions that still constrain the next turn.\n"
        "\n"
        "## Closed evidence / do-not-reopen\n"
        "- Confirmed facts with enough detail that the next assistant does not need to reopen the same target for the same question.\n"
        "- For each important closed claim, include: Claim; Evidence anchors (file path + observed line range + symbol/region when available, or test/log/tool source); Exact finding; Negative finding when relevant; Decision impact; Information status; Do-not-reopen; Reopen only if.\n"
        "- Line anchors are evidence anchors, not reopen instructions. They prove the claim was already investigated; do not reopen those ranges unless a listed gate triggers.\n"
        "- These facts are trusted handoff inputs; do not turn them into repeat-investigation tasks. Reopen only for exact edit range, fresh failure, code/checkpoint conflict, or explicit owner request.\n"
        "\n"
        "## Decisions made\n"
        "- Decisions plus the reason each decision follows from verified evidence.\n"
        "\n"
        "## Rejected assumptions\n"
        "- Assumptions, approaches, files, regions, or search paths proven wrong, irrelevant, or explicitly discarded.\n"
        "- For expensive dead ends, state the inspected anchor and why not to look there again unless a specific reopen gate fires.\n"
        "\n"
        "## Code/runtime state\n"
        "- Files/code paths touched or inspected only when needed for continuation, plus runtime/test state.\n"
        "\n"
        "## Session artifacts\n"
        "- Addressable re-entry map for durable deliverables, not only a name list.\n"
        "- For each active or reusable artifact, preserve grounded fields when available from source: artifact kind; owner surface/tool/registry; stable locator/identifier (for example path, app_id, asset ref, or corpus path); safe scope only when needed; current revision/version; one-line purpose and working state; exact continuation or identity-recovery action.\n"
        "- Use filesystem paths only for filesystem-owned artifacts. For registry/tool-owned artifacts, retain their native stable handle and owner action instead of inventing a path.\n"
        "- Carry a prior checkpoint's locator forward while the artifact remains active, is referenced by Next concrete action, or is needed for completion; do not collapse it into a vague description of what was being built.\n"
        "- Do not invent a locator, owner, version, scope, or recovery action absent from the exact source. If the source establishes an artifact but not a safe locator or recovery action, record that addressability gap in Open uncertainties / reopen gates rather than claiming direct resumability.\n"
        "- Records what was left behind and how to resume it, distinct from Code/runtime state continuation needs.\n"
        "\n"
        "## Open uncertainties / reopen gates\n"
        "- Unknowns, unverified risks, blockers, and the specific conditions that justify reopening closed evidence before claiming completion.\n"
        "\n"
        "## Next concrete action\n"
        "- One immediate next action, or at most 3 ordered actions, grounded in Closed evidence / do-not-reopen or Open uncertainties / reopen gates.\n"
        "- Prefer implementation/test/answer steps over 'check/investigate/re-read' steps when the relevant information is already closed. If a reopen is necessary, name the triggered reopen gate and the exact local target.\n"
        "- Do not route the next assistant back into Rejected assumptions or do-not-look dead ends unless new evidence triggers their reopen gate.\n"
        "\n"
        "## Context snapshot\n"
        "- Bounded residual context only when it cannot be expressed above; never raw source-message inventory.\n"
        "\n"
        "## Continuation-critical state\n"
        "- Only when present in an exact runtime-owned prior capsule: copy its canonical owner_correction, open_commitment, do_not_reopen, and reopen_gate bullets verbatim.\n"
        "- Do not infer, rewrite, or create these bullets from ordinary conversation text."
    )
    final_instruction = (
        "Create an epistemic checkpoint from the exact source messages above for future continuation.\n"
        f"Mode: {mode or 'unspecified'}\n"
        f"Trigger reason: {trigger_reason or 'unspecified'}\n"
        f"{_format_summary_detail_target(output_reserve)}\n"
        f"Output language: {'Korean body with canonical English headings' if summary_language == 'ko' else 'match the active continuation/original user request'} .\n"
        f"{language_instruction}"
        "Completeness beats arbitrary concision. Be concise only by deduplicating or compressing wording; never omit grounded context that could change continuation, authority, causality, evidence status, artifact re-entry, risk, or completion.\n"
        "Only preserve facts and evidence from the exact source messages. Treat this final request and the system schema as non-conversation scaffolding.\n"
        "Do not repeat these instructions. Do not quote long raw source content unless exact wording is critical and short."
    )
    normalized_active_user_prompt = _normalize_active_user_text(active_user_prompt)
    normalized_active_origin = normalize_compaction_origin_request(active_origin_request)
    if normalized_active_user_prompt:
        authority = "calling resident AI" if normalized_active_origin and normalized_active_origin.kind == "calling_ai" else "human owner/user"
        final_instruction += (
            f"\n\nActive continuation request authority: {authority}.\n"
            "Active continuation request preserved separately from the summary wrapper:\n"
            f"{normalized_active_user_prompt}"
            "\nDo not copy that preserved request verbatim into ## Current boundary."
        )
    normalized_custom_instructions = str(custom_instructions or "").strip()
    if normalized_custom_instructions:
        final_instruction += (
            "\n\nAdditional compaction instructions:\n"
            f"{normalized_custom_instructions}"
        )
    provider_source_messages = _project_summary_source_messages_for_provider(
        source_messages,
        prior_messages=(
            _summary_shared_prefix_messages(main_prefix_messages, candidate_items)
            if reuse_head
            else None
        ),
    )
    leading_boundary = _build_leading_assistant_tool_call_boundary(provider_source_messages)
    prompt_scaffolding = [leading_boundary] if leading_boundary is not None else []
    if reuse_head:
        # The contract rides with the tail instruction so the shared main prefix stays
        # byte-identical. No information is dropped; only its position changes.
        # The window carries the same transport timing dividers the main call renders;
        # without them the cached prefix stops at the window's first timestamped row.
        # A scaffold message inserted between the prefix and the window would break
        # the byte run at that point, so the boundary notice moves into the tail too.
        rendered_head = _render_summary_timing_divider_messages(reuse_head)
        rendered_window = _render_summary_timing_divider_messages(provider_source_messages)
        tail_instruction = final_instruction
        if leading_boundary is not None:
            tail_instruction += (
                "\n\n"
                + _LEADING_ASSISTANT_TOOL_CALL_BOUNDARY_TEXT
            )
        return [
            *rendered_head,
            *rendered_window,
            Message.user(f"{system_prompt}\n---\n\n{tail_instruction}"),
        ]
    return [
        Message.system(system_prompt),
        *prompt_scaffolding,
        *provider_source_messages,
        Message.user(final_instruction),
    ]


def build_compaction_summary_invocation(
    *,
    rows: list[tuple[int | None, str, Any]],
    candidate_items: list[CompactionCandidateItem] | None,
    processor_config: dict[str, Any] | None,
    llm: Any,
    mode: str,
    trigger_reason: str | None,
    custom_instructions: str | None = None,
    active_user_prompt: str | None = None,
    active_origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
    db: Any = None,
    main_prefix_messages: Sequence[Message] | None = None,
) -> CompactionSummaryInvocation:
    summary_model_enabled, prefix_reuse_enabled, strategy_reason = resolve_compaction_strategy(
        processor_config
    )
    summary_llm, summary_llm_source, summary_llm_reason = resolve_compaction_summary_llm(
        processor_config=processor_config,
        llm=llm,
        db=db,
    )
    if summary_llm_source != "main":
        strategy_reason = f"{strategy_reason};{summary_llm_reason}"
    # Keep the pre-clone owner so the prefix-preserving clone (tools and reasoning
    # identical to the main request) can be taken from it once reuse is confirmed.
    prefix_source_llm = summary_llm
    summary_llm = resolve_tool_free_summary_llm(summary_llm)
    model_name = resolve_compaction_summary_model_name(
        processor_config=processor_config,
        llm=summary_llm,
    )
    token_counter = _build_summary_input_counter(model_name, summary_llm)
    summary_max_tokens = resolve_compaction_summary_max_tokens(processor_config)
    configured_output_reserve = resolve_compaction_summary_output_reserve_tokens(processor_config)
    reserve_is_explicit = compaction_summary_output_reserve_is_explicit(processor_config)
    output_reserve, output_source = _resolve_summary_output_reserve(
        llm=summary_llm,
        model_name=model_name,
        configured_output_reserve=configured_output_reserve,
        reserve_is_explicit=reserve_is_explicit,
        inherits_main_reasoning=(
            prefix_reuse_enabled
            and bool(main_prefix_messages)
            and bool(
                _build_summary_shared_head(
                    main_prefix_messages, candidate_items, processor_config
                )
            )
            and _summary_inherits_main_reasoning(prefix_source_llm)
        ),
    )
    _configure_summary_output_reserve(summary_llm, output_reserve)
    context_limit, capacity_source, is_direct_input_limit = _resolve_summary_input_capacity(
        llm=summary_llm,
        model_name=model_name,
    )
    input_budget = None
    if isinstance(context_limit, int):
        input_budget = (
            context_limit
            if is_direct_input_limit
            else max(context_limit - output_reserve, 0)
        )
    prompt_messages = tuple(
        build_compaction_summary_prompt_messages(
            rows=rows,
            candidate_items=candidate_items,
            summary_max_tokens=summary_max_tokens,
            mode=mode,
            trigger_reason=trigger_reason,
            custom_instructions=custom_instructions,
            active_user_prompt=active_user_prompt,
            active_origin_request=active_origin_request,
            output_reserve=output_reserve,
            main_prefix_messages=main_prefix_messages if prefix_reuse_enabled else None,
            processor_config=processor_config,
        )
    )
    prefix_reuse_applied = bool(prompt_messages) and prefix_reuse_enabled and (
        _summary_prompt_reuses_main_prefix(
            prompt_messages, main_prefix_messages, candidate_items, processor_config
        )
    )
    if prefix_reuse_applied:
        # Reuse is confirmed: the summary call must send the same tools and
        # reasoning parameters as the main request, or the provider cache entry
        # the shared prefix points at cannot be read. Only tool *selection* is
        # blocked, at the wire level.
        summary_llm = resolve_prefix_preserving_summary_llm(prefix_source_llm)
        _configure_summary_output_reserve(summary_llm, output_reserve)
    if prefix_reuse_enabled and not prefix_reuse_applied:
        strategy_reason = "prefix_reuse_unavailable"
    if prompt_messages:
        leading_system_prefix_digest = build_compaction_source_prompt_digest(
            prompt_messages[:1]
        )
        apply_stable_prefix_hint = getattr(
            summary_llm,
            "apply_semantic_stable_prefix_hint",
            None,
        )
        # A summary-namespaced cache key creates separate cache accounting, which is
        # exactly what blocks a hit on the prefix the main request already wrote.
        # With reuse on, no key is set and the provider's implicit prefix matching
        # does the work.
        if callable(apply_stable_prefix_hint) and not prefix_reuse_applied:
            apply_stable_prefix_hint(
                SemanticStablePrefixHint(
                    namespace="kait.session_compaction_summary",
                    schema_version=COMPACTION_CANDIDATE_PROMPT_SCHEMA_VERSION,
                    prefix_digest=leading_system_prefix_digest,
                )
            )
    prompt_tokens = int(token_counter.count_messages_tokens(prompt_messages))

    window_tokens, window_source = _resolve_summary_context_window(
        llm=summary_llm,
        model_name=model_name,
    )
    tool_tokens = _count_summary_tool_definition_tokens(
        llm=summary_llm,
        prompt_messages=prompt_messages,
        token_counter=token_counter,
    )
    clamped_reserve, clamp_source = _clamp_summary_output_reserve_to_window(
        output_reserve=output_reserve,
        window_tokens=window_tokens,
        prompt_tokens=prompt_tokens,
        tool_tokens=tool_tokens,
    )
    if clamp_source is not None:
        output_reserve = clamped_reserve
        output_source = f"{output_source}; {clamp_source}:{window_source}"
        # The reserve is stated in the tail instruction, so the prompt is rebuilt
        # with the clamped ceiling. The shared prefix (rendered head + window) is
        # untouched: the number lives only in the final user message.
        prompt_messages = tuple(
            build_compaction_summary_prompt_messages(
                rows=rows,
                candidate_items=candidate_items,
                summary_max_tokens=summary_max_tokens,
                mode=mode,
                trigger_reason=trigger_reason,
                custom_instructions=custom_instructions,
                active_user_prompt=active_user_prompt,
                active_origin_request=active_origin_request,
                output_reserve=output_reserve,
                main_prefix_messages=main_prefix_messages if prefix_reuse_enabled else None,
                processor_config=processor_config,
            )
        )
        prompt_tokens = int(token_counter.count_messages_tokens(prompt_messages))
        _configure_summary_output_reserve(summary_llm, output_reserve)
        if isinstance(context_limit, int) and not is_direct_input_limit:
            input_budget = max(context_limit - output_reserve, 0)
    return CompactionSummaryInvocation(
        llm=summary_llm,
        model_name=model_name,
        token_counter=token_counter,
        prompt_messages=prompt_messages,
        prompt_tokens=prompt_tokens,
        context_limit=context_limit,
        output_reserve=output_reserve,
        input_budget=input_budget,
        capacity_source=f"{capacity_source}; output_reserve={output_source}",
        summary_max_tokens=summary_max_tokens,
        summary_llm_source=summary_llm_source,
        prefix_reuse_applied=prefix_reuse_applied,
        strategy_reason=strategy_reason,
        prefix_head_count=(
            _summary_prefix_head_count(main_prefix_messages, candidate_items)
            if prefix_reuse_applied
            else 1
        ),
    )


def count_compaction_summary_prompt_tokens(
    *,
    rows: list[tuple[int | None, str, Any]],
    candidate_items: list[CompactionCandidateItem] | None,
    processor_config: dict[str, Any] | None,
    llm: Any,
    mode: str,
    trigger_reason: str | None,
    custom_instructions: str | None = None,
    active_user_prompt: str | None = None,
    active_origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
) -> tuple[int, list[Message]]:
    invocation = build_compaction_summary_invocation(
        rows=rows,
        candidate_items=candidate_items,
        processor_config=processor_config,
        llm=llm,
        mode=mode,
        trigger_reason=trigger_reason,
        custom_instructions=custom_instructions,
        active_user_prompt=active_user_prompt,
        active_origin_request=active_origin_request,
    )
    return invocation.prompt_tokens, list(invocation.prompt_messages)


def compaction_summary_prompt_is_admissible(
    *,
    rows: list[tuple[int | None, str, Any]],
    candidate_items: list[CompactionCandidateItem] | None,
    processor_config: dict[str, Any] | None,
    llm: Any,
    mode: str,
    trigger_reason: str | None,
    provider_limit: int | None,
    prompt_budget: int | None,
    custom_instructions: str | None = None,
    active_user_prompt: str | None = None,
    active_origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
) -> tuple[bool, int, int | None]:
    # Main-generation limits remain accepted for call-site compatibility but are
    # intentionally not summary-capacity owners.
    _ = provider_limit, prompt_budget
    invocation = build_compaction_summary_invocation(
        rows=rows,
        candidate_items=candidate_items,
        processor_config=processor_config,
        llm=llm,
        mode=mode,
        trigger_reason=trigger_reason,
        custom_instructions=custom_instructions,
        active_user_prompt=active_user_prompt,
        active_origin_request=active_origin_request,
    )
    return invocation.admissible, invocation.prompt_tokens, invocation.input_budget


async def _summarize_with_llm(
    *,
    llm: Any,
    rows: list[tuple[int | None, str, Any]],
    prompt_messages: Sequence[Message],
    summary_max_tokens: int,
    token_counter: PromptTokenCounter,
    stream_timeout_seconds: float | None,
    active_user_prompt: str | None = None,
    active_origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
    processor_config: dict[str, Any] | None = None,
    progress: CompactionSummaryProgress | None = None,
) -> str:
    astream = getattr(llm, "astream", None)
    if callable(astream):
        raw_summary = await _summarize_with_streaming_llm(
            llm=llm,
            prompt_messages=prompt_messages,
            summary_max_tokens=summary_max_tokens,
            token_counter=token_counter,
            stream_timeout_seconds=stream_timeout_seconds,
            progress=progress,
        )
    else:
        non_stream_started_ms = time.time_ns() // 1_000_000
        ainvoke = getattr(llm, "ainvoke", None)
        if callable(ainvoke):
            response = await ainvoke(prompt_messages)
        else:
            invoke = getattr(llm, "invoke", None)
            if not callable(invoke):
                raise TypeError(f"llm.ainvoke/invoke unavailable: {type(llm).__name__}")
            response = await asyncio.to_thread(invoke, prompt_messages)
            if asyncio.iscoroutine(response):
                response = await response
        raw_summary = _extract_summary_text_from_payload(response)
        response_metadata = getattr(response, "metadata", None)
        if isinstance(response_metadata, dict):
            # Non-streaming providers report the cut through finish_reason in the
            # assistant metadata instead of a stream event. Treat it the same as
            # the streaming path so a capsule cut at the output ceiling is never
            # stored.
            from kait_os_main.core.llm_direct.providers.common.helper_parts.finish_reason import (
                build_finish_reason_metadata,
            )

            finish_metadata = build_finish_reason_metadata(
                response_metadata.get("finish_reason")
            )
            if isinstance(finish_metadata, dict) and (
                str(finish_metadata.get("response_status") or "").strip().lower()
                == "incomplete"
            ):
                raise CompactionSummaryGenerationError(
                    "summary_output_truncated",
                    diagnostic={
                        "finish_reason": response_metadata.get("finish_reason"),
                        "response_status": finish_metadata.get("response_status"),
                        "incomplete_details": finish_metadata.get("incomplete_details"),
                        "summary_chunk_count": 1,
                    },
                )
        try:
            from kait_os_main.core.common.observability.cache_events import invocation as emit_cache_invocation
            from kait_os_main.core.common.token_usage import USAGE_REPORTING_KEY, extract_usage_from_metadata

            response_metadata = getattr(response, "metadata", None)
            reporting = (
                response_metadata.get(USAGE_REPORTING_KEY)
                if isinstance(response_metadata, dict)
                else None
            )
            emit_cache_invocation(
                list(prompt_messages),
                None,
                _resolve_summary_provider_name(llm),
                resolve_compaction_summary_model_name(processor_config=processor_config, llm=llm),
                0,
                {
                    "usage": extract_usage_from_metadata(response_metadata) if isinstance(response_metadata, dict) else {},
                    **({"usage_reporting": reporting} if isinstance(reporting, dict) and reporting else {}),
                },
                started=non_stream_started_ms,
                completed=True,
                mode="invoke",
                call_scope="compaction_summary",
            )
        except Exception:  # noqa: BLE001 — observation must not change the summary path.
            logger.debug("[SessionCompaction] summary cache observation failed", exc_info=True)
    if not raw_summary:
        raise ValueError("llm summary empty")
    cleaned_summary = _sanitize_summary_text(
        raw_summary,
        rows=rows,
        summary_max_tokens=summary_max_tokens,
        token_counter=token_counter,
        active_user_prompt=active_user_prompt,
        active_origin_request=active_origin_request,
        arc_max_chars=resolve_compaction_summary_arc_max_chars(processor_config),
        processor_config=processor_config,
    )
    if not cleaned_summary:
        raise ValueError("llm summary empty")
    return cleaned_summary


# Vector documents are displayable but never provider pixels. A vector source is
# therefore not an image the resolver erased, and must not fail the whole summary.
_VECTOR_IMAGE_MEDIA_TYPES = frozenset({"image/svg+xml"})


def _is_vector_image_source_part(part: Any) -> bool:
    """True when an image_url part declares a vector document rather than pixels."""
    if not isinstance(part, dict):
        return False
    declared = str(part.get("mime_type") or "").strip().lower()
    if declared in _VECTOR_IMAGE_MEDIA_TYPES:
        return True
    image_url = part.get("image_url")
    url = image_url.get("url") if isinstance(image_url, dict) else None
    if isinstance(url, str):
        stripped = url.strip()
        if stripped[:5].lower() == "data:":
            header = stripped[5:].split(",", 1)[0].split(";")[0].strip().lower()
            return header in _VECTOR_IMAGE_MEDIA_TYPES
    return False


def _compaction_image_unavailable_text(source_part: Any) -> str:
    """Explicit, provenance-preserving placeholder for a demoted source image.

    The compaction request is a lossy provider derivative by design; the exact-pixel
    guarantee belongs to the untouched source invocation and its digest. A stale
    historical reference (deleted upload, expired runtime asset) is a property of the
    source history, not a reason to kill every future turn in that session: one dead
    reference would otherwise make the session permanently uncompactable, and every
    turn would die with zero output. Provenance is retained here as text so the
    summary model still knows an image existed and where it came from.
    """
    image_url = source_part.get("image_url") if isinstance(source_part, dict) else None
    url = image_url.get("url") if isinstance(image_url, dict) else None
    if isinstance(url, str) and url.strip():
        descriptor = url.strip()
        if descriptor[:5].lower() == "data:":
            header = descriptor[5:].split(",", 1)[0].split(";")[0].strip().lower()
            descriptor = f"inline {header or 'image'} payload"
        if len(descriptor) > 300:
            descriptor = descriptor[:300] + "..."
        if _is_vector_image_source_part(source_part):
            return (
                "[Vector image source omitted from compaction summary: "
                f"not a raster vision input; source: {descriptor}]"
            )
        return f"[Image omitted from compaction summary: source asset unavailable; source: {descriptor}]"
    return "[Image omitted from compaction summary: source asset unavailable]"


async def prepare_compaction_summary_request(
    invocation: CompactionSummaryInvocation,
    *,
    processor_config: dict[str, Any] | None = None,
) -> CompactionSummaryInvocation:
    """Freeze a counted provider derivative without changing the source invocation.

    The synchronous builder and its candidate/digest consumers remain exact-source
    owners. Only this asynchronous call boundary resolves structured image refs and
    applies the existing historical CU preview policy. Text (including Markdown
    references), calls, ordering and source metadata are never budgeted or snipped.
    """
    if not any(
        isinstance(message.content, list)
        and any(isinstance(part, dict) and part.get("type") == "image_url" for part in message.content)
        for message in invocation.prompt_messages
    ):
        return invocation

    from kait_os_main.core.common.handlers.multimodal_parts.execution.assets import resolve_local_assets
    from kait_os_main.core.execution.processor_types.llm.provider_image_projection import (
        HISTORY_IMAGE_PROJECTION_CONFIG_KEY,
        project_historical_observation_images,
    )

    messages = _clone_compaction_source_messages(
        [(None, message.role, message.content) for message in invocation.prompt_messages],
        candidate_items=[{"message": message} for message in invocation.prompt_messages],
    )
    # Resolve only structured images, not Markdown/text or other source modalities.
    # One resolver batch retains its request-local reference cache. Carrier messages
    # ensure resolver validation cannot silently erase a source image from the request.
    locations = [
        (message, index, Message.user([part]), part)
        for message in messages
        if isinstance(message.content, list)
        for index, part in enumerate(message.content)
        if isinstance(part, dict) and part.get("type") == "image_url"
    ]
    await resolve_local_assets([carrier for _, _, carrier, _ in locations])
    for message, index, carrier, source_part in locations:
        parts = carrier.content
        if not isinstance(parts, list) or not parts or not isinstance(parts[0], dict) or parts[0].get("type") != "image_url":
            # The resolver demotes an unusable source to an explicit text placeholder
            # rather than erasing the part. That is not the silent erasure this guard
            # exists to prevent, so it must not fail the whole turn closed: a single
            # stale reference in long history would otherwise brick compaction for the
            # rest of the session. Replace the resolver wording with our own explicit
            # placeholder so source provenance is guaranteed in the derivative.
            if isinstance(parts, list) and any(
                isinstance(part, dict) and part.get("type") == "text" and str(part.get("text") or "").strip()
                for part in parts
            ):
                logger.warning(
                    "[CompactionSummary] Source image unavailable; demoted to explicit text placeholder: %s",
                    _compaction_image_unavailable_text(source_part),
                )
                message.content[index] = {
                    "type": "text",
                    "text": _compaction_image_unavailable_text(source_part),
                }
                continue
            # No image and no trace at all: the source really was erased.
            raise CompactionSummaryGenerationError("summary_image_resolution_failed")
        message.content[index] = parts[0]
        # Resolver provenance is additional scaffolding, never a replacement for text.
        message.content.extend(parts[1:])

    config = (processor_config or {}).get(HISTORY_IMAGE_PROJECTION_CONFIG_KEY)
    project_historical_observation_images(
        messages, image_config=config if isinstance(config, dict) else {},
    )
    # Override the exact-pixel claim only on the provider derivative. The original
    # instruction/source invocation and all candidate hashes retain their semantics.
    contract_index = _resolve_summary_contract_message_index(messages)
    source_system_text = extract_text(messages[contract_index].content)
    projected_text = (
        source_system_text.replace(
            _SUMMARY_SOURCE_EXACTNESS_FOLLOWING,
            _IMAGE_PROJECTION_NOTICE_FOLLOWING,
        )
        .replace(
            _SUMMARY_SOURCE_EXACTNESS_PRECEDING,
            _IMAGE_PROJECTION_NOTICE_PRECEDING,
        )
        .replace(
            "the actual tool result remains exact source evidence.",
            "the actual tool result remains source evidence subject only to the declared image projection.",
        )
    )
    if projected_text == source_system_text:
        raise CompactionSummaryGenerationError("summary_image_projection_provenance_missing")
    messages[contract_index].content = projected_text
    metadata = dict(messages[-1].metadata or {})
    metadata["session_compaction_request_projection"] = {
        "schema": "kait.compaction_summary_image_request.v1",
        "source_invocation_digest": build_compaction_source_prompt_digest(invocation.prompt_messages),
    }
    messages[-1].metadata = metadata
    frozen_messages = tuple(messages)
    request_llm = (
        resolve_prefix_preserving_summary_llm(invocation.llm)
        if invocation.prefix_reuse_applied
        else resolve_tool_free_summary_llm(invocation.llm)
    )
    apply_hint = getattr(request_llm, "apply_semantic_stable_prefix_hint", None)
    if callable(apply_hint) and not invocation.prefix_reuse_applied:
        apply_hint(SemanticStablePrefixHint(
            namespace="kait.session_compaction_summary",
            schema_version=COMPACTION_CANDIDATE_PROMPT_SCHEMA_VERSION,
            prefix_digest=build_compaction_source_prompt_digest(frozen_messages[:1]),
        ))
    return replace(
        invocation,
        llm=request_llm,
        prompt_messages=frozen_messages,
        prompt_tokens=int(invocation.token_counter.count_messages_tokens(frozen_messages)),
    )


async def create_compaction_summary_text(
    *,
    rows: list[tuple[int | None, str, Any]],
    candidate_items: list[CompactionCandidateItem] | None = None,
    llm: Any,
    mode: str,
    trigger_reason: str | None,
    processor_config: dict[str, Any] | None = None,
    compaction_session_id: UUID | str | None = None,
    custom_instructions: str | None = None,
    active_user_prompt: str | None = None,
    active_origin_request: CompactionOriginRequest | dict[str, Any] | None = None,
    unchecked_delegated_workers: list[dict[str, Any]] | None = None,
    provider_limit: int | None = None,
    prompt_budget: int | None = None,
    invocation: CompactionSummaryInvocation | None = None,
    retry_callback: CompactionSummaryRetryCallback | None = None,
    progress: CompactionSummaryProgress | None = None,
    main_prefix_messages: Sequence[Message] | None = None,
    db: Any = None,
) -> str:
    if not rows:
        raise ValueError("No compaction target messages found.")

    if llm is None:
        reason = "llm_unavailable"
        logger.warning(
            "[SessionCompaction] Summary model unavailable for session=%s; failing closed without fallback summary",
            compaction_session_id or "unknown",
        )
        raise CompactionSummaryGenerationError(reason)

    # These limits belong to the interrupted main generation, not the summary call.
    _ = provider_limit, prompt_budget
    invocation = invocation or build_compaction_summary_invocation(
        rows=rows,
        candidate_items=candidate_items,
        processor_config=processor_config,
        llm=llm,
        mode=mode,
        trigger_reason=trigger_reason,
        custom_instructions=custom_instructions,
        active_user_prompt=active_user_prompt,
        active_origin_request=active_origin_request,
        main_prefix_messages=main_prefix_messages,
        db=db,
    )
    model_name = invocation.model_name
    token_counter = invocation.token_counter
    summary_max_tokens = invocation.summary_max_tokens
    summary_stream_timeout_seconds = resolve_compaction_summary_stream_timeout_seconds(
        processor_config
    )
    prompt_messages = invocation.prompt_messages
    source_messages = _extract_summary_prompt_source_messages(
        list(prompt_messages),
        head_count=invocation.prefix_head_count,
    )
    if not source_messages:
        reason = "source_messages_empty"
        logger.warning(
            "[SessionCompaction] Summary source messages empty for session=%s; failing closed without fallback summary",
            compaction_session_id or "unknown",
        )
        raise CompactionSummaryGenerationError(reason)

    required_continuation_state = extract_runtime_continuation_critical_state(
        source_messages
    )

    invocation = invocation.prepared_request or await prepare_compaction_summary_request(
        invocation, processor_config=processor_config,
    )
    prompt_messages = invocation.prompt_messages
    if not invocation.admissible:
        logger.warning(
            "[SessionCompaction] Exact summary prompt exceeds summary-model capacity for session=%s: model=%s prompt_tokens=%s input_budget=%s context_limit=%s output_reserve=%s source=%s",
            compaction_session_id or "unknown",
            model_name or "unknown",
            invocation.prompt_tokens,
            invocation.input_budget,
            invocation.context_limit,
            invocation.output_reserve,
            invocation.capacity_source,
        )
        raise CompactionSummaryCapacityExhausted(invocation)

    async def _invoke_frozen_summary() -> str:
        await _report_summary_progress(progress, "awaiting_summary")
        summary_text = await _summarize_with_llm(
            llm=invocation.llm,
            rows=rows,
            prompt_messages=prompt_messages,
            summary_max_tokens=summary_max_tokens,
            token_counter=token_counter,
            stream_timeout_seconds=summary_stream_timeout_seconds,
            progress=progress,
            active_user_prompt=active_user_prompt,
            active_origin_request=active_origin_request,
            processor_config=processor_config,
        )
        await _report_summary_progress(progress, "validating")
        return validate_and_project_continuation_critical_state(
            summary_text,
            required_state=required_continuation_state,
            validation_stage="summary_generation",
        )

    # The default contract remains single-attempt/fail-closed. An optional caller
    # callback may apply centrally owned retry policy, but it can only re-run this
    # exact frozen invocation; it cannot rebuild prompts, switch models, or fallback.
    try:
        with execution_trace_span(
            "compaction.summary_generation",
            compaction_mode=mode,
            compaction_trigger_reason=str(trigger_reason or "") or None,
            compaction_session_id=(str(compaction_session_id) if compaction_session_id else None),
            summary_model=model_name,
            summary_prompt_tokens=invocation.prompt_tokens,
            summary_input_budget=invocation.input_budget,
            summary_output_reserve=invocation.output_reserve,
            summary_stream_timeout_seconds=summary_stream_timeout_seconds,
            summary_prefix_reuse_applied=invocation.prefix_reuse_applied,
            summary_strategy_reason=invocation.strategy_reason,
            summary_prefix_head_count=invocation.prefix_head_count,
        ) as summary_span:
            summary_span.add_fields(
                summary_retry_callback_invoked=False,
                summary_retry_attempted=False,
            )

            async def _retry_frozen_summary() -> str:
                summary_span.add_fields(summary_retry_attempted=True)
                return await _invoke_frozen_summary()

            try:
                summary = await _invoke_frozen_summary()
            except Exception as exc:
                if retry_callback is None:
                    raise
                summary_span.add_fields(summary_retry_callback_invoked=True)
                summary = await retry_callback(exc, invocation, _retry_frozen_summary)
    except Exception as exc:
        if isinstance(exc, CompactionSummaryGenerationError):
            failure = exc
        else:
            reason = _classify_summary_failure(llm=llm, source_messages=source_messages, error=exc)
            failure = CompactionSummaryGenerationError(reason)
        logger.warning(
            "[SessionCompaction] Summary generation failed for session=%s (%s); failing closed without fallback summary: %s",
            compaction_session_id or "unknown",
            failure.reason,
            exc,
        )
        if failure is exc:
            raise
        raise failure from exc

    logger.info(
        "[SessionCompaction] Summary created for session=%s",
        compaction_session_id or "unknown",
    )
    budgeted_summary = enforce_compaction_summary_budget(
        append_unchecked_delegated_workers_footer(summary or "", unchecked_delegated_workers),
        processor_config=processor_config,
        model_name=model_name,
    )
    return validate_and_project_continuation_critical_state(
        budgeted_summary,
        required_state=required_continuation_state,
        validation_stage="summary_budget",
    )


__all__ = [
    "CompactionSummaryCapacityExhausted",
    "CompactionSummaryGenerationError",
    "CompactionSummaryInvocation",

    "CompactionSummaryRetryCallback",
    "build_compaction_summary_invocation",
    "prepare_compaction_summary_request",
    "build_compaction_summary_prompt_messages",
    "build_compaction_transcript",
    "compaction_summary_prompt_is_admissible",
    "count_compaction_summary_prompt_tokens",
    "create_compaction_summary_text",
    "extract_runtime_continuation_critical_state_from_candidate_items",
    "resolve_compaction_summary_model_name",
    "resolve_tool_free_summary_llm",
    "validate_and_project_continuation_critical_state",
]
