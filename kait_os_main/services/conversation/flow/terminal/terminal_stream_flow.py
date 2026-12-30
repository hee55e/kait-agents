"""Terminal stream flow helpers for ConversationService."""

from __future__ import annotations

import copy
from typing import Any, Awaitable, Callable


def _deepcopy_if_dict(value: Any) -> dict[str, Any]:
    return copy.deepcopy(value) if isinstance(value, dict) else {}


def _resolve_renderable_progress(
    *,
    processed: dict[str, Any],
    latest_cognitive_segments: list[dict[str, Any]] | None,
    has_renderable_interrupted_progress: Callable[..., bool] | None,
) -> bool:
    if not callable(has_renderable_interrupted_progress):
        return False
    return bool(
        has_renderable_interrupted_progress(
            final_response=processed.get("final_response"),
            ui_response_stream=processed.get("ui_stream"),
            response_metadata=processed.get("metadata") if isinstance(processed.get("metadata"), dict) else None,
            cognitive_segments=latest_cognitive_segments,
        )
    )


def derive_terminal_event_state(
    *,
    processed: dict[str, Any],
    interrupt_mode: str,
    latest_cognitive_segments: list[dict[str, Any]] | None = None,
    extract_terminal_event_reason: Callable[[dict[str, Any]], str | None],
    should_persist_interrupted: Callable[..., bool],
    resolve_interrupted_reason_policy: Callable[..., dict[str, Any]] | None = None,
    has_renderable_interrupted_progress: Callable[..., bool] | None = None,
) -> dict[str, Any]:
    event_type = processed.get("event")
    is_interrupted = event_type == "pipeline_interrupted"
    event_reason = extract_terminal_event_reason(processed)
    reason_policy: dict[str, Any] | None = None
    persist_interrupted = True
    has_renderable_progress = False
    if is_interrupted:
        has_renderable_progress = _resolve_renderable_progress(
            processed=processed,
            latest_cognitive_segments=latest_cognitive_segments,
            has_renderable_interrupted_progress=has_renderable_interrupted_progress,
        )
        if callable(resolve_interrupted_reason_policy):
            metadata = processed.get("metadata")
            stream_error = metadata.get("stream_error") if isinstance(metadata, dict) else None
            diagnostic_kwargs = {"stream_error": stream_error} if isinstance(stream_error, dict) else {}
            reason_policy = resolve_interrupted_reason_policy(
                interrupt_mode=interrupt_mode,
                event_reason=event_reason,
                has_renderable_progress=has_renderable_progress,
                **diagnostic_kwargs,
            )
        if isinstance(reason_policy, dict) and "should_persist_backend" in reason_policy:
            persist_interrupted = bool(reason_policy.get("should_persist_backend"))
        else:
            persist_interrupted = bool(
                should_persist_interrupted(
                    interrupt_mode,
                    event_reason,
                    has_renderable_progress=has_renderable_progress,
                )
            )
    return {
        "event_type": event_type,
        "is_interrupted": is_interrupted,
        "event_reason": event_reason,
        "reason_category": (reason_policy or {}).get("category"),
        "reason_policy": _deepcopy_if_dict(reason_policy),
        "has_renderable_progress": has_renderable_progress,
        "should_persist_interrupted": persist_interrupted,
    }


async def persist_terminal_event_outcome(
    *,
    state: dict[str, Any],
    processed: dict[str, Any],
    latest_cognitive_segments: list[dict[str, Any]] | None,
    interrupt_mode: str,
    log: Any,
    handle_pipeline_end: Callable[..., Awaitable[bool]],
    handle_pipeline_end_kwargs: dict[str, Any],
) -> bool:
    is_interrupted = bool(state.get("is_interrupted"))
    event_reason = state.get("event_reason")
    reason_category = state.get("reason_category")
    should_persist_interrupted = bool(state.get("should_persist_interrupted"))
    persistence_completed = False

    if is_interrupted:
        log.info(
            f"[ConversationService] ⚠️ pipeline_interrupted detected "
            f"(reason: {event_reason or 'unknown'}, category: {reason_category or 'unknown'}), "
            f"interrupt_mode={interrupt_mode}"
        )
        if should_persist_interrupted:
            if latest_cognitive_segments:
                processed["latest_cognitive_segments"] = latest_cognitive_segments
            persistence_completed = bool(
                await handle_pipeline_end(processed=processed, **handle_pipeline_end_kwargs)
            )
        else:
            log.info("[ConversationService] 🧭 Skipping interrupted persistence (policy declined backend retention)")
        return persistence_completed

    log.info("[ConversationService] 🎯 pipeline_end detected, calling _handle_pipeline_end")
    return bool(await handle_pipeline_end(processed=processed, **handle_pipeline_end_kwargs))


def should_emit_session_updated(*, is_interrupted: bool, should_persist_interrupted: bool) -> bool:
    return not (is_interrupted and not should_persist_interrupted)
