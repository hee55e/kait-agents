"""Self-describing view of how this turn's context is assembled.

Every other filter answers a question about the world or the request. This one
answers a question about the *observation itself*: which filters actually run,
in what order, why each one is present, and where the cache boundary sits.

It exists because an AI that cannot see its own assembly will confidently
misjudge it. A live example: a filter was believed absent while it was in fact
injected, and a runtime-refresh limitation string was believed authoritative
while it contradicted observed behaviour. Both failures came from the absence
of this projection, not from missing capability.

Honesty contract: this filter renders from build-time state only. It states
what it cannot observe rather than implying completeness.
"""

from __future__ import annotations

import logging
import os
import time
from html import escape
from typing import Any

from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.schemas.context import ContextPart
from kait_os_main.schemas.context_keys import (
    CONTEXT_DIRTY_FILTERS,
    CONTEXT_FILTER_ACTIVATION_TRACE,
    CONTEXT_FILTER_DISPATCH_TRACE,
    CONTEXT_FILTER_LATENCY_TRACE,
    PIPELINE_STATE_RUN_CACHE,
)

logger = logging.getLogger(__name__)

_SECTION_DEFAULTS: dict[str, bool] = {
    "show_order": True,
    "show_activation": True,
    "show_cache": True,
    "show_process": True,
    "show_boundary": True,
}

#: Hard ceiling on rendered characters. This filter is diagnostic, not content.
_DEFAULT_MAX_CHARS = 2400
_MAX_EVENTS = 24

#: Cache scopes that survive across turns. The live taxonomy observed from the
#: registry is exactly {processor_static, session_memoized, request_dynamic,
#: volatile_runtime}; anything else is treated as volatile rather than assumed
#: stable, so an unknown scope can never inflate the stable set.
_STABLE_CACHE_SCOPES = frozenset({"processor_static", "session_memoized"})


def _truthy(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "off"}
    return bool(value)


def _attr(value: Any) -> str:
    if value is None:
        return "none"
    return escape(str(value), quote=True)


def _bounded_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(minimum, min(maximum, parsed))


def _manifest_view(filter_type: str) -> dict[str, Any]:
    """Best-effort manifest lookup; never raise into the render path."""
    try:
        from kait_os_main.core.context.filters.registry import get_filter_registry

        manifest = get_filter_registry().get_filter_manifest(filter_type)
        return manifest if isinstance(manifest, dict) else {}
    except Exception:
        logger.debug("context_assembly_filter: manifest lookup failed for %s", filter_type, exc_info=True)
        return {}


def _process_start_epoch() -> float | None:
    """Process creation time when psutil is available; else None (unknown)."""
    try:
        import psutil  # type: ignore

        return float(psutil.Process(os.getpid()).create_time())
    except Exception:
        return None


class ContextAssemblyFilter(BaseContextFilter):
    """Report the effective filter order, activation lineage and cache boundary.

    Orthogonal to ``processor_unit`` (what this module is), ``llm_config`` (what
    request leaves) and ``ai_active_work_index`` (what other sessions are doing).
    This one answers *how the observation in this turn was put together*.
    """

    filter_type = "context_assembly"
    requires_database = False

    def __init__(self, db_connection=None) -> None:
        super().__init__(db_connection)

    async def apply(self, processor, pipeline_state: dict[str, Any]) -> list[ContextPart]:
        config = getattr(processor, "config", None) if processor is not None else None
        config = config if isinstance(config, dict) else {}

        filter_cfg = config.get("context_assembly_filter")
        filter_cfg = filter_cfg if isinstance(filter_cfg, dict) else {}
        if filter_cfg.get("enabled") is False:
            return []

        sections = {
            name: _truthy(filter_cfg.get(name), default) for name, default in _SECTION_DEFAULTS.items()
        }
        max_chars = _bounded_int(filter_cfg.get("max_chars"), _DEFAULT_MAX_CHARS, 600, 8000)

        try:
            content = self._render(pipeline_state, sections, max_chars=max_chars)
            metadata: dict[str, Any] = {
                "source_filter": "context_assembly_filter",
                "sections": [name for name, enabled in sections.items() if enabled],
            }
        except Exception:
            # A silent disappearance would itself be an assembly lie.
            logger.warning("context_assembly_filter: render failed", exc_info=True)
            content = '<context_assembly status="unavailable"/>'
            metadata = {"source_filter": "context_assembly_filter", "render_failed": True}

        return [ContextPart(type="system_prompt", content=content, metadata=metadata)]

    # ------------------------------------------------------------------ render

    def _render(
        self,
        pipeline_state: dict[str, Any],
        sections: dict[str, bool],
        *,
        max_chars: int,
    ) -> str:
        state = pipeline_state if isinstance(pipeline_state, dict) else {}
        run_cache = state.get(PIPELINE_STATE_RUN_CACHE)
        run_cache = run_cache if isinstance(run_cache, dict) else {}
        trace = run_cache.get(CONTEXT_FILTER_ACTIVATION_TRACE)
        trace = trace if isinstance(trace, dict) else {}

        order = [str(name) for name in (trace.get("effective_filter_order") or []) if str(name)]
        events = [event for event in (trace.get("events") or []) if isinstance(event, dict)]
        dirty = [str(name) for name in (run_cache.get(CONTEXT_DIRTY_FILTERS) or []) if str(name)]
        latency = run_cache.get(CONTEXT_FILTER_LATENCY_TRACE)
        dispatch = run_cache.get(CONTEXT_FILTER_DISPATCH_TRACE)

        position = order.index(self.filter_type) + 1 if self.filter_type in order else 0

        header = (
            f'<context_assembly schema="kait.context_assembly.v1"'
            f' position="{_attr(position)}"'
            f' total="{_attr(len(order))}"'
            f' trace="{_attr("present" if trace else "absent")}">'
        )
        lines = [header]

        if sections["show_order"]:
            lines.extend(self._render_order(order, dirty))

        if sections["show_activation"]:
            lines.extend(self._render_activation(events))

        if sections["show_cache"]:
            lines.extend(self._render_cache(order, dirty, latency, dispatch))

        if sections["show_process"]:
            lines.extend(self._render_process())

        if sections["show_boundary"]:
            lines.extend(self._render_boundary(position, len(order)))

        lines.append("</context_assembly>")

        content = "\n".join(lines)
        if len(content) <= max_chars:
            return content

        # Degrade by dropping whole blocks, never by truncating XML mid-tag.
        trimmed = [header]
        if sections["show_order"]:
            trimmed.extend(self._render_order(order, dirty))
        if sections["show_boundary"]:
            trimmed.extend(self._render_boundary(position, len(order)))
        trimmed.append('  <truncated reason="max_chars" omitted="activation,cache,process"/>')
        trimmed.append("</context_assembly>")
        return "\n".join(trimmed)

    def _render_order(self, order: list[str], dirty: list[str]) -> list[str]:
        if not order:
            return ['  <order source="unknown" count="0" note="activation trace unavailable"/>']
        lines = [f'  <order source="activation_trace" count="{len(order)}">']
        for index, name in enumerate(order, start=1):
            manifest = _manifest_view(name)
            output_type = str(manifest.get("output_type") or "unknown")
            caching = manifest.get("caching") if isinstance(manifest.get("caching"), dict) else {}
            cache_scope = str(caching.get("cache_scope") or "unknown")
            cacheable = "true" if caching.get("cacheable") is True else "false"
            flags = []
            if name in dirty:
                flags.append("dirty")
            if name == self.filter_type:
                flags.append("self")
            flag_attr = f' flags="{_attr(",".join(flags))}"' if flags else ""
            lines.append(
                f'    <filter position="{index}" type="{_attr(name)}"'
                f' output="{_attr(output_type)}"'
                f' cacheable="{cacheable}" cache_scope="{_attr(cache_scope)}"{flag_attr}/>'
            )
        lines.append("  </order>")
        return lines

    def _render_activation(self, events: list[dict[str, Any]]) -> list[str]:
        if not events:
            # Absence of events is itself information: selection came from the
            # stored pipeline without any normalization or auto-activation.
            return [
                '  <activation events="0" note="no activation events recorded; order came '
                'from stored selection without normalization or auto-activation"/>'
            ]
        lines = [f'  <activation events="{len(events)}">']
        for event in events[:_MAX_EVENTS]:
            name = event.get("filter_name") or event.get("filter_type") or "unknown"
            lines.append(
                f'    <event filter="{_attr(name)}"'
                f' kind="{_attr(event.get("activation_kind"))}"'
                f' reason="{_attr(event.get("reason"))}"'
                f' source="{_attr(event.get("source"))}"'
                f' action="{_attr(event.get("action"))}"/>'
            )
        if len(events) > _MAX_EVENTS:
            lines.append(f'    <omitted count="{len(events) - _MAX_EVENTS}"/>')
        lines.append("  </activation>")
        return lines

    def _render_cache(
        self,
        order: list[str],
        dirty: list[str],
        latency: Any,
        dispatch: Any,
    ) -> list[str]:
        stable: list[str] = []
        volatile: list[str] = []
        for name in order:
            manifest = _manifest_view(name)
            caching = manifest.get("caching") if isinstance(manifest.get("caching"), dict) else {}
            scope = str(caching.get("cache_scope") or "")
            if caching.get("cacheable") is True and scope in _STABLE_CACHE_SCOPES:
                stable.append(name)
            else:
                volatile.append(name)

        latency_count = len(latency) if isinstance(latency, list) else 0
        dispatch_count = len(dispatch) if isinstance(dispatch, list) else 0

        return [
            f'  <cache stable="{_attr(",".join(stable) or "none")}"'
            f' volatile="{_attr(",".join(volatile) or "none")}"'
            f' dirty="{_attr(",".join(dirty) or "none")}"'
            f' latency_samples="{latency_count}"'
            f' dispatch_samples="{dispatch_count}"/>'
        ]

    def _render_process(self) -> list[str]:
        name = str(os.getenv("KAIT_PROCESS_NAME") or "<unset>")
        pid = os.getpid()
        started = _process_start_epoch()
        module_file = ""
        module_mtime: float | None = None
        try:
            module_file = str(__file__)
            module_mtime = os.path.getmtime(module_file)
        except OSError:
            module_mtime = None

        # A source file newer than the process means the loaded code may not
        # match disk. Reporting both timestamps lets the reader decide instead
        # of asserting a reload that cannot be proven from here.
        staleness = "unknown"
        if started is not None and module_mtime is not None:
            staleness = "source_newer_than_process" if module_mtime > started else "loaded_matches_disk"

        attrs = [
            f'name="{_attr(name)}"',
            f'pid="{_attr(pid)}"',
            f'code_staleness="{_attr(staleness)}"',
        ]
        if started is not None:
            attrs.append(f'started_at="{_attr(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)))}"')
        if module_mtime is not None:
            attrs.append(f'module_mtime="{_attr(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(module_mtime)))}"')
        return [f"  <process {' '.join(attrs)}/>"]

    def _render_boundary(self, position: int, total: int) -> list[str]:
        after = max(0, total - position) if position else 0
        return [
            "  <boundary>",
            "    <rule>Order is the declared build-time order from the activation trace, "
            "not the final rendered section order.</rule>",
            f"    <rule>Filters after position {position} ({after} of {total}) have not run yet "
            "when this filter executes; their output is not observable here.</rule>",
            "    <rule>This filter cannot observe its own rendered output, the final assembled "
            "prompt, or the final token count.</rule>",
            "    <rule>An absent activation trace means the trace was not recorded, not that "
            "no filters were selected.</rule>",
            "    <rule>code_staleness compares source mtime to process start; it does not prove "
            "whether a hot reload occurred.</rule>",
            "  </boundary>",
        ]


__all__ = ["ContextAssemblyFilter"]
