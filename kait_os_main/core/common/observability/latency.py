"""Shared latency/bottleneck observability helpers.

All runtime paths that want to promote small-but-real bottlenecks to backend
WARNING records should use this module instead of ad-hoc duration checks.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from enum import Enum
from typing import Any

from .execution_trace import emit_execution_trace


class LatencySeverity(str, Enum):
    """Stable latency classification for logs and observability traces."""

    OK = "ok"
    NOTICE = "notice"
    WARNING = "warning"


@dataclass(frozen=True)
class LatencyProbeResult:
    """Result of one latency probe classification."""

    phase: str
    operation: str
    duration_ms: float
    warning_threshold_ms: float
    notice_threshold_ms: float | None
    severity: LatencySeverity

    @property
    def exceeded(self) -> bool:
        return self.severity is LatencySeverity.WARNING

    def to_trace_fields(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "trace_event": "latency_bottleneck",
            "phase": self.phase,
            "operation": self.operation,
            "duration_ms": round(self.duration_ms, 3),
            "warning_threshold_ms": round(self.warning_threshold_ms, 3),
            "latency_severity": self.severity.value,
        }
        if self.notice_threshold_ms is not None:
            payload["notice_threshold_ms"] = round(self.notice_threshold_ms, 3)
        return payload


@dataclass(frozen=True)
class PerformanceBudgetTarget:
    """Named zero-regression performance budget target.

    Budget targets are metadata contracts over latency probes. They are not
    storage authorities and do not change runtime semantics by themselves.
    """

    name: str
    owner: str
    phase: str
    operation: str
    warning_env: str
    warning_default_ms: float
    notice_env: str | None
    notice_default_ms: float | None
    benchmark_target_ms: float
    description: str

    def to_trace_fields(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "performance_budget_name": self.name,
            "performance_budget_owner": self.owner,
            "performance_budget_target_ms": round(float(self.benchmark_target_ms), 3),
        }
        if self.description:
            payload["performance_budget_description"] = self.description
        return payload


_FALSEY = {"", "0", "false", "off", "none", "disabled", "no"}


_PERFORMANCE_BUDGET_TARGETS: dict[str, PerformanceBudgetTarget] = {
    "session_search": PerformanceBudgetTarget(
        name="session_search",
        owner="L5 PostgresFTSProvider + L4 session_turn_search_documents read model",
        phase="session_search",
        operation="search_session_history",
        warning_env="KAIT_SESSION_SEARCH_WARNING_MS",
        warning_default_ms=500.0,
        notice_env="KAIT_SESSION_SEARCH_NOTICE_MS",
        notice_default_ms=150.0,
        benchmark_target_ms=250.0,
        description="Session history search budget preserving scope, filter, fallback, and result-shape semantics.",
    ),
    "tool_latency": PerformanceBudgetTarget(
        name="tool_latency",
        owner="L1 Tool Execution Gate",
        phase="tool_execution_gate",
        operation="tool_gate_phase",
        warning_env="KAIT_TOOL_LATENCY_WARNING_MS",
        warning_default_ms=2000.0,
        notice_env="KAIT_TOOL_LATENCY_NOTICE_MS",
        notice_default_ms=500.0,
        benchmark_target_ms=250.0,
        description="Tool-call gate budget preserving permission, lock, schema/env, dispatch, and normalization semantics.",
    ),
    "skill_preflight": PerformanceBudgetTarget(
        name="skill_preflight",
        owner="Skill preflight/catalog snapshot loader",
        phase="skill_preflight",
        operation="merge_user_skill_manifests",
        warning_env="KAIT_SKILL_PREFLIGHT_WARNING_MS",
        warning_default_ms=500.0,
        notice_env="KAIT_SKILL_PREFLIGHT_NOTICE_MS",
        notice_default_ms=100.0,
        benchmark_target_ms=100.0,
        description="Skill catalog/preflight budget; metadata-only manifests are loaded before invocation while full Skill bodies remain lazy-loaded.",
    ),
    "skill_context_filter": PerformanceBudgetTarget(
        name="skill_context_filter",
        owner="SkillContextFilter metadata catalog disclosure",
        phase="context_filter",
        operation="skill_context_filter",
        warning_env="KAIT_SKILL_CONTEXT_FILTER_WARNING_MS",
        warning_default_ms=250.0,
        notice_env="KAIT_SKILL_CONTEXT_FILTER_NOTICE_MS",
        notice_default_ms=50.0,
        benchmark_target_ms=50.0,
        description="Skill model-facing catalog rendering budget; exposes metadata/frontmatter only and never loads Skill bodies.",
    ),
    "invoke_skill_body_chars": PerformanceBudgetTarget(
        name="invoke_skill_body_chars",
        owner="invoke_skill lazy body loader",
        phase="skill_invocation",
        operation="lazy_load_body",
        warning_env="KAIT_INVOKE_SKILL_BODY_WARNING_MS",
        warning_default_ms=500.0,
        notice_env="KAIT_INVOKE_SKILL_BODY_NOTICE_MS",
        notice_default_ms=100.0,
        benchmark_target_ms=100.0,
        description="Skill invocation lazy-load budget; selected original body is loaded intact at invocation and measured with body character count.",
    ),
    "arq_queue_wait": PerformanceBudgetTarget(
        name="arq_queue_wait",
        owner="Layer 2 execution backend + ARQ graph/memory workers",
        phase="arq_queue_wait",
        operation="queue_ready_to_worker_start",
        warning_env="KAIT_ARQ_QUEUE_WAIT_WARNING_MS",
        warning_default_ms=1000.0,
        notice_env="KAIT_ARQ_QUEUE_WAIT_NOTICE_MS",
        notice_default_ms=250.0,
        benchmark_target_ms=500.0,
        description="Queue wait budget for Windows-safe execution scaling through ARQ worker processes/max_jobs instead of Uvicorn server workers.",
    ),
    "streaming_delivery_efficiency": PerformanceBudgetTarget(
        name="streaming_delivery_efficiency",
        owner="Layer 1 stream normalization + Layer 2 conversation delivery adapter",
        phase="streaming_delivery",
        operation="orchestrator_event_loop",
        warning_env="KAIT_STREAMING_DELIVERY_WARNING_MS",
        warning_default_ms=1000.0,
        notice_env="KAIT_STREAMING_DELIVERY_NOTICE_MS",
        notice_default_ms=250.0,
        benchmark_target_ms=250.0,
        description="Streaming delivery budget preserving token/tool/terminal ordering while keeping per-event parsing, classification, and trace overhead bounded.",
    ),
    "stream_progress_checkpoint": PerformanceBudgetTarget(
        name="stream_progress_checkpoint",
        owner="Layer 2 conversation stream-progress durability checkpoint",
        phase="stream_progress_checkpoint",
        operation="persist_boundary",
        warning_env="KAIT_STREAM_PROGRESS_CHECKPOINT_WARNING_MS",
        warning_default_ms=500.0,
        notice_env="KAIT_STREAM_PROGRESS_CHECKPOINT_NOTICE_MS",
        notice_default_ms=150.0,
        benchmark_target_ms=100.0,
        description=(
            "Durability checkpoint budget for the streaming assistant boundary. This probe runs on the "
            "worker event loop between token deliveries, so its cost is charged directly against every "
            "concurrent turn on the same worker. The probe also carries chars_delta and ms_per_new_char "
            "so a checkpoint that is expensive relative to the progress it records is visible as write "
            "amplification rather than only as raw latency."
        ),
    ),
    "shell_command_wall_time": PerformanceBudgetTarget(
        name="shell_command_wall_time",
        owner="Shell CommandRunnerHandler + Runtime Mount Registry",
        phase="shell_command_wall_time",
        operation="shell_action",
        warning_env="KAIT_SHELL_COMMAND_WALL_TIME_WARNING_MS",
        warning_default_ms=30000.0,
        notice_env="KAIT_SHELL_COMMAND_WALL_TIME_NOTICE_MS",
        notice_default_ms=5000.0,
        benchmark_target_ms=250.0,
        description="Shell command/action occupancy budget separating user command wall time from generic Tool Execution Gate dispatch latency while preserving mount, policy, timeout, ledger, and result semantics.",
    ),
}


def get_performance_budget_targets() -> dict[str, PerformanceBudgetTarget]:
    """Return the registered zero-regression performance budget targets."""

    return dict(_PERFORMANCE_BUDGET_TARGETS)


def resolve_performance_budget_target(name: str) -> PerformanceBudgetTarget:
    """Resolve a named performance budget target fail-closed."""

    normalized = str(name or "").strip().lower()
    target = _PERFORMANCE_BUDGET_TARGETS.get(normalized)
    if target is None:
        raise ValueError(f"Unknown performance budget target: {name!r}")
    return target


def performance_budget_trace_fields(name: str) -> dict[str, Any]:
    """Return structured trace metadata for a named budget target."""

    return resolve_performance_budget_target(name).to_trace_fields()


def resolve_latency_threshold_ms(
    env_name: str,
    default_ms: float,
    *,
    minimum_ms: float = 0.0,
) -> float:
    """Resolve a latency threshold from an environment variable safely."""

    raw_value = os.getenv(env_name)
    if raw_value is None:
        return float(default_ms)
    normalized = raw_value.strip().lower()
    if normalized in _FALSEY:
        return float("inf")
    try:
        value = float(normalized)
    except (TypeError, ValueError):
        return float(default_ms)
    if value < minimum_ms:
        return float(default_ms)
    return value


def classify_latency(
    *,
    phase: str,
    operation: str,
    duration_ms: float,
    warning_threshold_ms: float,
    notice_threshold_ms: float | None = None,
) -> LatencyProbeResult:
    """Classify duration against warning/notice thresholds."""

    severity = LatencySeverity.OK
    if duration_ms >= warning_threshold_ms:
        severity = LatencySeverity.WARNING
    elif notice_threshold_ms is not None and duration_ms >= notice_threshold_ms:
        severity = LatencySeverity.NOTICE

    return LatencyProbeResult(
        phase=str(phase or "unknown"),
        operation=str(operation or "unknown"),
        duration_ms=max(0.0, float(duration_ms)),
        warning_threshold_ms=float(warning_threshold_ms),
        notice_threshold_ms=float(notice_threshold_ms) if notice_threshold_ms is not None else None,
        severity=severity,
    )


def record_performance_budget_probe(
    logger: logging.Logger,
    *,
    budget_name: str,
    duration_ms: float,
    phase: str | None = None,
    operation: str | None = None,
    warning_threshold_ms: float | None = None,
    notice_threshold_ms: float | None = None,
    extra_fields: dict[str, Any] | None = None,
    message: str | None = None,
) -> LatencyProbeResult:
    """Record a latency probe tagged with a named performance budget.

    This is a thin budget metadata layer over ``record_latency_probe``. It keeps
    latency/probe semantics centralized while allowing warning trace receipts to
    aggregate by performance budget.
    """

    target = resolve_performance_budget_target(budget_name)
    budget_fields = target.to_trace_fields()
    if isinstance(extra_fields, dict):
        budget_fields.update(extra_fields)
    resolved_warning = (
        float(warning_threshold_ms)
        if warning_threshold_ms is not None
        else resolve_latency_threshold_ms(target.warning_env, target.warning_default_ms)
    )
    if notice_threshold_ms is not None:
        resolved_notice: float | None = float(notice_threshold_ms)
    elif target.notice_env is not None and target.notice_default_ms is not None:
        resolved_notice = resolve_latency_threshold_ms(target.notice_env, target.notice_default_ms)
    else:
        resolved_notice = None
    return record_latency_probe(
        logger,
        phase=phase or target.phase,
        operation=operation or target.operation,
        duration_ms=duration_ms,
        warning_threshold_ms=resolved_warning,
        notice_threshold_ms=resolved_notice,
        extra_fields=budget_fields,
        message=message,
    )


def record_latency_probe(
    logger: logging.Logger,
    *,
    phase: str,
    operation: str,
    duration_ms: float,
    warning_threshold_ms: float,
    notice_threshold_ms: float | None = None,
    extra_fields: dict[str, Any] | None = None,
    message: str | None = None,
) -> LatencyProbeResult:
    """Log/trace a latency probe and return the typed classification.

    Warning-level latency records intentionally include structured extras already
    supported by ``EngineProblemTraceFormatter``: ``duration_ms``, ``phase``,
    ``status``, and ``trace_event``. This makes bottlenecks visible in backend
    warning/problem traces without inventing a separate log owner.
    """

    result = classify_latency(
        phase=phase,
        operation=operation,
        duration_ms=duration_ms,
        warning_threshold_ms=warning_threshold_ms,
        notice_threshold_ms=notice_threshold_ms,
    )
    log_extra = result.to_trace_fields()
    log_extra["status"] = result.severity.value
    if isinstance(extra_fields, dict):
        log_extra.update(extra_fields)

    if result.severity is LatencySeverity.WARNING:
        if message:
            logger.warning(message, extra=log_extra)
        else:
            logger.warning(
                "[LatencyProbe] %s.%s exceeded %.1fms threshold: %.1fms",
                result.phase,
                result.operation,
                result.warning_threshold_ms,
                result.duration_ms,
                extra=log_extra,
            )
        trace_fields = dict(log_extra)
        trace_fields["bottleneck_phase"] = trace_fields.pop("phase", result.phase)
        trace_status = str(trace_fields.pop("status", "warning") or "warning")
        emit_execution_trace(
            "latency_probe",
            status=trace_status,
            **trace_fields,
        )
    elif result.severity is LatencySeverity.NOTICE:
        if message:
            logger.info(message, extra=log_extra)
        else:
            logger.info(
                "[LatencyProbe] %s.%s duration %.1fms",
                result.phase,
                result.operation,
                result.duration_ms,
                extra=log_extra,
            )
    else:
        logger.debug(
            "[LatencyProbe] %s.%s duration %.1fms",
            result.phase,
            result.operation,
            result.duration_ms,
            extra=log_extra,
        )
    return result


__all__ = [
    "LatencyProbeResult",
    "LatencySeverity",
    "PerformanceBudgetTarget",
    "classify_latency",
    "get_performance_budget_targets",
    "performance_budget_trace_fields",
    "record_latency_probe",
    "record_performance_budget_probe",
    "resolve_latency_threshold_ms",
    "resolve_performance_budget_target",
]
