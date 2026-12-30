"""Browser-use post-action observation and bounded stability decision.

DOM/CDP acquisition and session-state translation stay with the adapter. These
four ports read the current adapter operation/settings at each original use;
no session or adapter proxy and no Chromium policy convergence is introduced.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from kait_os_main.services.browser.interaction import build_action_verification, build_display_snapshot


@dataclass(frozen=True)
class ActionSettleRuntime:
    read_probe: Callable[[], Awaitable[dict[str, object]]]
    apply_probe: Callable[[dict[str, object]], None]
    read_timeout: Callable[[], float]
    read_interval: Callable[[], float]


async def build_reduced_post_action_payload(
    runtime: ActionSettleRuntime,
    *,
    baseline: dict[str, object],
) -> dict[str, object]:
    current = await runtime.read_probe()
    runtime.apply_probe(current)
    changed = probe_change_signature(current) != probe_change_signature(baseline)
    ready = bool(current.get("probe_observed")) and bool(current.get("ready")) and not bool(current.get("is_loading"))
    verification = build_action_verification(
        before=baseline,
        after=current,
        changed=changed,
        settled=False,
    )
    payload = {
        "document_observation": current.get("document_observation"),
        "post_action_url": current.get("url"),
        "post_action_title": current.get("title"),
        "post_action_text_excerpt": current.get("text_excerpt") or current.get("text_sample"),
        "post_action_text_length": current.get("text_length"),
        "post_action_interactive_elements": current.get("interactive_elements"),
        "post_action_active_element": current.get("active_element"),
        "post_action_active_element_role": current.get("active_element_role"),
        "post_action_active_element_value": current.get("active_element_value"),
        "post_action_selection_start": current.get("selection_start"),
        "post_action_selection_end": current.get("selection_end"),
        "post_action_probe_observed": bool(current.get("probe_observed")),
        "post_action_document_ready_state": current.get("document_ready_state"),
        "post_action_ready": ready,
        "post_action_loading": bool(current.get("is_loading")),
        "post_action_changed": changed,
        "post_action_settled": False,
        "post_action_hint": "reduced post-action probe completed without a settle wait; use screenshot or explicit verification if settlement matters",
        "verification": verification.to_dict(),
    }
    display_snapshot = build_display_snapshot(current)
    if display_snapshot is not None:
        payload["display_snapshot"] = display_snapshot.to_dict()
    return payload


def probe_signature(probe: dict[str, object]) -> tuple[object, ...]:
    return (
        probe.get("url"),
        probe.get("title"),
        probe.get("interactive_elements"),
        probe.get("tab_count"),
        probe.get("target_id"),
        probe.get("connected"),
        probe.get("probe_observed"),
        probe.get("document_ready_state"),
        probe.get("is_loading"),
        probe.get("ready"),
        probe.get("text_length"),
        probe.get("text_excerpt"),
        probe.get("active_element"),
        probe.get("active_element_role"),
        probe.get("active_element_value"),
        probe.get("selection_start"),
        probe.get("selection_end"),
    )


def probe_change_signature(probe: dict[str, object]) -> tuple[object, ...]:
    """Return user-visible state only, excluding probe/readiness transport metadata."""

    return (
        probe.get("url"),
        probe.get("title"),
        probe.get("interactive_elements"),
        probe.get("tab_count"),
        probe.get("target_id"),
        probe.get("text_length"),
        probe.get("text_excerpt"),
        probe.get("active_element"),
        probe.get("active_element_role"),
        probe.get("active_element_value"),
        probe.get("selection_start"),
        probe.get("selection_end"),
    )


async def wait_for_post_action_settle(
    runtime: ActionSettleRuntime,
    *,
    baseline: dict[str, object],
) -> dict[str, object]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + runtime.read_timeout()
    observed_change = False
    stable_ready_reads = 0
    settled = False
    last_signature: tuple[object, ...] | None = None
    current = baseline
    baseline_change_signature = probe_change_signature(baseline)

    while True:
        current = await runtime.read_probe()
        current_signature = probe_signature(current)
        current_observed = bool(current.get("probe_observed"))
        if probe_change_signature(current) != baseline_change_signature:
            observed_change = True
        current_ready = current_observed and bool(current.get("ready")) and not bool(current.get("is_loading"))
        if current_ready:
            stable_ready_reads = stable_ready_reads + 1 if current_signature == last_signature else 1
        else:
            stable_ready_reads = 0
        last_signature = current_signature
        if stable_ready_reads >= 2:
            settled = True
            break
        if loop.time() >= deadline:
            break
        await asyncio.sleep(runtime.read_interval())

    runtime.apply_probe(current)
    verification = build_action_verification(
        before=baseline,
        after=current,
        changed=observed_change,
        settled=settled,
    )
    payload = {
        "document_observation": current.get("document_observation"),
        "post_action_url": current.get("url"),
        "post_action_title": current.get("title"),
        "post_action_text_excerpt": current.get("text_excerpt") or current.get("text_sample"),
        "post_action_text_length": current.get("text_length"),
        "post_action_interactive_elements": current.get("interactive_elements"),
        "post_action_active_element": current.get("active_element"),
        "post_action_active_element_role": current.get("active_element_role"),
        "post_action_active_element_value": current.get("active_element_value"),
        "post_action_selection_start": current.get("selection_start"),
        "post_action_selection_end": current.get("selection_end"),
        "post_action_probe_observed": bool(current.get("probe_observed")),
        "post_action_document_ready_state": current.get("document_ready_state"),
        "post_action_ready": bool(current.get("ready")),
        "post_action_loading": bool(current.get("is_loading")),
        "post_action_changed": observed_change,
        "post_action_settled": settled,
        "post_action_hint": (
            "page state changed after action"
            if settled and observed_change
            else "no probe-based page-state change observed; page was ready and stable, use screenshot or explicit verification for visual/canvas changes"
            if settled
            else "post-action DOM probe was unavailable; dispatch may still have succeeded, use screenshot or explicit verification"
            if not current.get("probe_observed")
            else "post-action DOM remained loading or did not become stable within the bounded settle window"
        ),
        "verification": verification.to_dict(),
    }
    display_snapshot = build_display_snapshot(current)
    if display_snapshot is not None:
        payload["display_snapshot"] = display_snapshot.to_dict()
    return payload
