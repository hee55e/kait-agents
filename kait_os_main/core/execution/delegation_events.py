from __future__ import annotations

from typing import Any

from kait_os_main.core.execution.semantic_durable_ledger import JOURNAL_EVENT_TYPE_WORKER_FACT

RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT = "direct_tool_result"
RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT = "parent_worker_fact"
RESULT_DELIVERY_SURFACE_PARENT_COMPLETION_REPORT = "parent_completion_report"
RESULT_DELIVERY_SURFACE_UNCHECKED_WORKER_PROJECTION = "unchecked_worker_projection"

RESULT_DELIVERY_REPORT_KIND_WAKE_RECEIPT = "wake_receipt"

# Launch-time caller intent for a sync (foreground wait) ticket: whether an
# observer wait timeout may promote the same ticket to parent worker_fact
# auto-wake. ``False`` is an explicit opt-out (for example ``background`` intent
# normalized to a bounded wait). The promotion owner is
# services/execution/session_continuation_admission.py.
RESULT_DELIVERY_WAIT_TIMEOUT_AUTO_WAKE_KEY = "wait_timeout_auto_wake"
RESULT_DELIVERY_SYNC_TIMEOUT_PROMOTION_REASON = "sync_timeout_promoted_to_notify"
RESULT_DELIVERY_SYNC_TIMEOUT_PROMOTED_FROM = "sync_wait_timeout"

_ALLOWED_RESULT_DELIVERY_SURFACES = {
    RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT,
    RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT,
    RESULT_DELIVERY_SURFACE_PARENT_COMPLETION_REPORT,
    RESULT_DELIVERY_SURFACE_UNCHECKED_WORKER_PROJECTION,
}


def _normalize_optional_text(value: Any) -> str | None:
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    return normalized or None


def coerce_delegation_bool(value: Any, *, default: bool = False) -> bool:
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off"}:
        return False
    return bool(value)


def normalize_result_delivery_surface(
    value: Any,
    *,
    default: str = RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT,
) -> str:
    normalized = _normalize_optional_text(value)
    if normalized == RESULT_DELIVERY_SURFACE_PARENT_COMPLETION_REPORT:
        # Legacy name from the earlier delivery-surface contract. A completion
        # report is now only a wake receipt; parent-side full output belongs to
        # the worker_fact journal fact.
        return RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT
    if normalized in _ALLOWED_RESULT_DELIVERY_SURFACES:
        return normalized
    return default


def build_result_delivery_metadata(
    *,
    execution_mode: str,
    await_notification: bool,
    track_in_parent_session: bool,
) -> dict[str, Any]:
    normalized_mode = str(execution_mode or "").strip().lower()
    if normalized_mode == "sync":
        primary_surface = RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT
    elif await_notification or track_in_parent_session:
        # Parent-side full worker output is owned by the append-only worker_fact
        # journal event. Parent completion reports and unchecked prompts are
        # wake/obligation projections only and must not carry an independent
        # full result body.
        primary_surface = RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT
    else:
        primary_surface = RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT

    return {
        "contract_version": 2,
        "expected_primary_surface": primary_surface,
        "execution_mode_at_launch": normalized_mode or "async",
        "direct_observer": primary_surface == RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT,
        "allow_full_parent_completion_report": False,
    }


def apply_result_delivery_surface_transition(
    input_data: dict[str, Any],
    *,
    primary_surface: Any,
    reason: Any,
    updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Switch ``metadata.result_delivery`` to one primary surface (pure helper).

    Single shape owner for every persisted delivery-surface transition. The
    caller owns locking, reload, and commit; this only rewrites the JSON it is
    given and returns it.
    """

    normalized_surface = normalize_result_delivery_surface(
        primary_surface,
        default=RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT,
    )
    metadata = (
        dict(input_data.get("metadata") or {})
        if isinstance(input_data.get("metadata"), dict)
        else {}
    )
    result_delivery = (
        dict(metadata.get("result_delivery") or {})
        if isinstance(metadata.get("result_delivery"), dict)
        else {}
    )
    result_delivery.setdefault("contract_version", 1)
    result_delivery["expected_primary_surface"] = normalized_surface
    result_delivery["direct_observer"] = (
        normalized_surface == RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT
    )
    result_delivery["allow_full_parent_completion_report"] = False
    result_delivery["last_transition_reason"] = (
        str(reason or "").strip() or "result_delivery_transition"
    )
    if normalized_surface == RESULT_DELIVERY_SURFACE_UNCHECKED_WORKER_PROJECTION:
        result_delivery["unchecked_projection_allowed"] = True
    else:
        result_delivery.pop("unchecked_projection_allowed", None)
    if updates:
        result_delivery.update(updates)
    metadata["result_delivery"] = result_delivery
    input_data["metadata"] = metadata
    return input_data


def extract_result_delivery_metadata(input_data: Any) -> dict[str, Any]:
    if not isinstance(input_data, dict):
        return {}
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return {}

    raw_delivery = metadata.get("result_delivery")
    if not isinstance(raw_delivery, dict):
        # Backward-compatible inference for legacy rows. Parent-linked legacy
        # async/track rows now resolve to parent_worker_fact so the parent-side
        # full worker output still has one append-only journal owner.
        delegation = metadata.get("delegation")
        if not isinstance(delegation, dict):
            return {}
        await_notification = coerce_delegation_bool(delegation.get("await_notification"), default=False)
        track_in_parent_session = coerce_delegation_bool(delegation.get("track_in_parent_session"), default=False)
        parent_linkage_available = bool(
            _normalize_optional_text(delegation.get("parent_execution_id"))
            and _normalize_optional_text(delegation.get("parent_tool_call_id"))
        )
        if await_notification or (track_in_parent_session and parent_linkage_available):
            primary_surface = RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT
        elif track_in_parent_session:
            primary_surface = RESULT_DELIVERY_SURFACE_UNCHECKED_WORKER_PROJECTION
        else:
            primary_surface = RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT
        return {
            "contract_version": 0,
            "expected_primary_surface": primary_surface,
            "allow_full_parent_completion_report": False,
            "direct_observer": primary_surface == RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT,
        }

    primary_surface = normalize_result_delivery_surface(
        raw_delivery.get("expected_primary_surface"),
        default=RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT,
    )
    return {
        "contract_version": raw_delivery.get("contract_version") or 1,
        "expected_primary_surface": primary_surface,
        "execution_mode_at_launch": _normalize_optional_text(raw_delivery.get("execution_mode_at_launch")),
        "direct_observer": coerce_delegation_bool(
            raw_delivery.get("direct_observer"),
            default=primary_surface == RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT,
        ),
        "allow_full_parent_completion_report": False,
    }


def extract_delegation_parent_linkage(input_data: Any) -> dict[str, str | None]:
    if not isinstance(input_data, dict):
        return {
            "parent_execution_id": None,
            "parent_tool_call_id": None,
            "parent_processor_id": None,
        }

    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return {
            "parent_execution_id": None,
            "parent_tool_call_id": None,
            "parent_processor_id": None,
        }

    delegation = metadata.get("delegation")
    if not isinstance(delegation, dict):
        return {
            "parent_execution_id": None,
            "parent_tool_call_id": None,
            "parent_processor_id": None,
        }

    return {
        "parent_execution_id": _normalize_optional_text(delegation.get("parent_execution_id")),
        "parent_tool_call_id": _normalize_optional_text(delegation.get("parent_tool_call_id")),
        "parent_processor_id": _normalize_optional_text(delegation.get("parent_processor_id")),
    }


def extract_delegation_metadata(input_data: object) -> dict[str, object]:
    if not isinstance(input_data, dict):
        return {}
    metadata = input_data.get("metadata")
    if not isinstance(metadata, dict):
        return {}
    delegation = metadata.get("delegation")
    return delegation if isinstance(delegation, dict) else {}


def should_await_parent_notification(input_data: object) -> bool:
    delegation = extract_delegation_metadata(input_data)
    return coerce_delegation_bool(delegation.get("await_notification"), default=False)


def should_track_in_parent_session(input_data: object) -> bool:
    delegation = extract_delegation_metadata(input_data)
    if "track_in_parent_session" not in delegation:
        return False
    return coerce_delegation_bool(delegation.get("track_in_parent_session"), default=False)


__all__ = [
    "coerce_delegation_bool",
    "extract_delegation_metadata",
    "should_await_parent_notification",
    "should_track_in_parent_session",
    "JOURNAL_EVENT_TYPE_WORKER_FACT",
    "RESULT_DELIVERY_REPORT_KIND_WAKE_RECEIPT",
    "RESULT_DELIVERY_SYNC_TIMEOUT_PROMOTED_FROM",
    "RESULT_DELIVERY_SYNC_TIMEOUT_PROMOTION_REASON",
    "RESULT_DELIVERY_WAIT_TIMEOUT_AUTO_WAKE_KEY",
    "RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT",
    "RESULT_DELIVERY_SURFACE_PARENT_WORKER_FACT",
    "RESULT_DELIVERY_SURFACE_PARENT_COMPLETION_REPORT",
    "RESULT_DELIVERY_SURFACE_UNCHECKED_WORKER_PROJECTION",
    "apply_result_delivery_surface_transition",
    "build_result_delivery_metadata",
    "extract_delegation_parent_linkage",
    "extract_result_delivery_metadata",
    "normalize_result_delivery_surface",
]
