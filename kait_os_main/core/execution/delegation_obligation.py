from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from xml.sax.saxutils import escape, quoteattr

from sqlalchemy import Boolean, String, and_, cast, or_, select
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from kait_os_main.core.execution.session_continuation_contract import (
    ADMISSION_STATE_DEFERRED,
    ADMISSION_STATE_SUPPRESSED,
    QUEUE_STATE_ENQUEUE_CLAIMED,
    QUEUE_STATE_ENQUEUE_FAILED,
    QUEUE_STATE_ENQUEUED,
    get_session_continuation_admission,
)
from kait_os_main.core.runtime.service_ports import mutate_execution_input_data_for_user
from kait_os_main.db_models.chat_session import ChatSession
from kait_os_main.db_models.execution_state import ExecutionState, ExecutionStatus
from kait_os_main.utils.json_utils import safe_json_dumps
from kait_os_main.utils.text_truncation import truncate_text_middle

DELEGATION_OBLIGATION_STATE_KEY = "unchecked_delegated_workers"
DELEGATION_OBLIGATION_SOURCE = "agent_delegate_tool"
DELEGATION_RESULT_CONSUMPTION_METADATA_KEY = "manual_result_consumption"
DELEGATION_RESULT_CONSUMPTION_VERSION = "kait.delegation_result_consumption.v1"

# Durable JSON linkage contract written by worker_fact_continuation_scheduler.
# Keep these storage keys local to this read model to avoid importing the
# scheduler execution graph back into the core delegation projection.
_TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE = "worker_fact_terminal_parent_continuation"
_TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY = "worker_fact_terminal_parent_continuation"
_WORKER_FACT_CONTINUATION_ENQUEUE_FAILED_CODE = "WORKER_FACT_CONTINUATION_ENQUEUE_FAILED"


class _JsonBooleanTrue(ColumnElement[bool]):
    """Match exact JSON boolean true without string/number coercion."""

    type = Boolean()
    inherit_cache = False
    _is_implicitly_boolean = True

    def __init__(self, root: Any, *path: str) -> None:
        self.root = root
        self.path = tuple(path)


@compiles(_JsonBooleanTrue, "postgresql")
def _compile_json_boolean_true_postgresql(
    element: _JsonBooleanTrue,
    compiler: Any,
    **kw: Any,
) -> str:
    root_sql = compiler.process(element.root, **kw)
    path_sql = ",".join(element.path)
    return f"({root_sql} #> '{{{path_sql}}}') = 'true'::jsonb"


@compiles(_JsonBooleanTrue, "sqlite")
def _compile_json_boolean_true_sqlite(
    element: _JsonBooleanTrue,
    compiler: Any,
    **kw: Any,
) -> str:
    root_sql = compiler.process(element.root, **kw)
    path_sql = "$." + ".".join(element.path)
    return f"json_type({root_sql}, '{path_sql}') = 'true'"

# Prompt-tail/compaction-footnote projection limits. These are not DB/query
# authority and do not decide worker completion; they bound the small unchecked
# obligation summary that ContextBuilder injects into the parent AI.
DELEGATION_OBLIGATION_DEFAULT_SCAN_LIMIT = 200
DELEGATION_OBLIGATION_MAX_SCAN_LIMIT = 1000
DELEGATION_OBLIGATION_DEFAULT_DISPLAY_LIMIT = 8
DELEGATION_OBLIGATION_MAX_DISPLAY_LIMIT = 20
DELEGATION_OBLIGATION_NOTIFICATION_MAX_CHARS = 3000

_TERMINAL_STATUSES = {
    str(ExecutionStatus.COMPLETED),
    str(ExecutionStatus.FAILED),
    str(ExecutionStatus.INTERRUPTED),
    str(ExecutionStatus.TIMEOUT),
}
_ACTIVE_STATUSES = {
    str(ExecutionStatus.PENDING),
    str(ExecutionStatus.RUNNING),
}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _coerce_text(value: Any) -> str:
    return str(value or "").strip()


def _coerce_uuid_text(value: Any) -> str:
    text = _coerce_text(value)
    if not text:
        return ""
    try:
        return str(UUID(text))
    except (TypeError, ValueError):
        return text


def _truncate_single_line(value: Any, *, max_chars: int = 180) -> str:
    text = " ".join(_coerce_text(value).split())
    if not text:
        return ""
    if len(text) <= max_chars:
        return text
    return " ".join(truncate_text_middle(text, max_chars=max_chars).split())


def _truncate_multiline(value: Any, *, max_chars: int = DELEGATION_OBLIGATION_NOTIFICATION_MAX_CHARS) -> str:
    text = _coerce_text(value)
    if not text:
        return ""
    if len(text) <= max_chars:
        return text
    return truncate_text_middle(text, max_chars=max_chars).rstrip()


def _coerce_utc_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = _coerce_text(value)
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _build_delegated_worker_timing_from_state(
    state: Any,
    *,
    observed_at: datetime | None = None,
) -> dict[str, Any]:
    """Return compact execution age/activity timing for progress and timeout decisions."""

    created_at = _coerce_utc_datetime(getattr(state, "created_at", None))
    updated_at = _coerce_utc_datetime(getattr(state, "updated_at", None))
    if created_at is None:
        return {}

    now = _coerce_utc_datetime(observed_at) or datetime.now(UTC)
    timing: dict[str, Any] = {
        "elapsed_seconds": max(0, int((now - created_at).total_seconds())),
    }
    if updated_at is not None:
        timing["last_update_age_seconds"] = max(0, int((now - updated_at).total_seconds()))
    return timing


def build_delegated_worker_progress_from_state(
    state: Any,
    *,
    observed_at: datetime | None = None,
) -> dict[str, Any] | None:
    """Return compact non-result progress/timing for wait and obligation decisions."""

    progress: dict[str, Any] = {}
    current_step = getattr(state, "current_step", None)
    total_steps = getattr(state, "total_steps", None)
    if isinstance(current_step, int) and current_step > 0:
        progress["current_step"] = current_step
    if isinstance(total_steps, int) and total_steps > 0:
        progress["total_steps"] = total_steps
    node_id = _truncate_single_line(getattr(state, "current_node_id", ""), max_chars=120)
    if node_id:
        progress["current_node_id"] = node_id

    current = progress.get("current_step")
    total = progress.get("total_steps")
    if isinstance(current, int) and isinstance(total, int):
        progress["summary"] = f"{current}/{total}"
    elif isinstance(current, int):
        progress["summary"] = str(current)

    progress.update(_build_delegated_worker_timing_from_state(state, observed_at=observed_at))
    return progress or None


def format_delegated_worker_progress_line(progress: dict[str, Any] | None) -> str | None:
    """Render worker progress as one compact line for token-lean parent projections."""

    if not isinstance(progress, dict) or not progress:
        return None
    parts: list[str] = []
    summary = progress.get("summary")
    if isinstance(summary, str) and summary:
        parts.append(f"step {summary}")
    node_id = progress.get("current_node_id")
    if isinstance(node_id, str) and node_id:
        parts.append(f"node {node_id}")
    elapsed = progress.get("elapsed_seconds")
    if isinstance(elapsed, int):
        parts.append(f"elapsed {elapsed}s")
    last_update_age = progress.get("last_update_age_seconds")
    if isinstance(last_update_age, int):
        parts.append(f"last update {last_update_age}s ago")
    return " · ".join(parts) or None


def _extract_textish_result(value: Any) -> str:
    if value in (None, "", []):
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        parts: list[str] = []
        for key in ("text", "content", "output_text", "summary", "message", "error", "reason"):
            item = value.get(key)
            text = _extract_textish_result(item)
            if text:
                parts.append(text)
        if parts:
            return "\n".join(parts)
        try:
            return safe_json_dumps(value, ensure_ascii=False)
        except Exception:
            return str(value)
    if isinstance(value, list):
        parts = [_extract_textish_result(item) for item in value]
        text_parts = [part for part in parts if part]
        if text_parts:
            return "\n".join(text_parts)
        try:
            return safe_json_dumps(value, ensure_ascii=False)
        except Exception:
            return str(value)
    return str(value).strip()


def _build_delegated_worker_result_notification(*, state: Any, execution_status: str) -> dict[str, Any] | None:
    if execution_status not in _TERMINAL_STATUSES:
        return None
    result_available = bool(
        _extract_textish_result(getattr(state, "final_output", None))
        or _extract_textish_result(getattr(state, "error_info", None))
    )
    if not result_available:
        return None
    return {
        "semantics": "worker_terminal_result_available_fetch_required",
        "result_available": True,
        "result_owner": "delegated_worker_ticket_or_parent_worker_fact",
        "fetch_action": "ai_network.fetch_result",
    }


def _extract_metadata(input_data: Any) -> dict[str, Any]:
    if not isinstance(input_data, dict):
        return {}
    metadata = input_data.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def extract_delegation_obligation_metadata(input_data: Any) -> dict[str, Any]:
    """Return the embedded parent-side delegation obligation metadata, if any."""

    metadata = _extract_metadata(input_data)
    if _coerce_text(metadata.get("source")) != DELEGATION_OBLIGATION_SOURCE:
        return {}
    delegation = metadata.get("delegation")
    return delegation if isinstance(delegation, dict) else {}


def delegation_tracking_enabled(input_data: Any) -> bool:
    delegation = extract_delegation_obligation_metadata(input_data)
    if not delegation:
        return False
    return delegation.get("track_in_parent_session") is True


def get_delegation_result_consumption_claim(input_data: Any) -> dict[str, Any]:
    """Return the durable first manual-consumption claim from the worker ticket ledger."""

    delegation = extract_delegation_obligation_metadata(input_data)
    marker = delegation.get(DELEGATION_RESULT_CONSUMPTION_METADATA_KEY)
    return dict(marker) if isinstance(marker, dict) else {}


def delegation_result_manually_consumed(input_data: Any) -> bool:
    """Treat both the canonical claim and legacy result_seen_at as consumption authority."""

    delegation = extract_delegation_obligation_metadata(input_data)
    claim = delegation.get(DELEGATION_RESULT_CONSUMPTION_METADATA_KEY)
    return bool(
        _coerce_text(delegation.get("result_seen_at"))
        or (
            isinstance(claim, dict)
            and claim.get("version") == DELEGATION_RESULT_CONSUMPTION_VERSION
            and claim.get("state") == "consumed"
            and _coerce_text(claim.get("claimed_at"))
        )
    )


def apply_delegation_result_consumption_claim(
    input_data: Any,
    *,
    claimed_at: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    """Install one immutable terminal-result consumption claim on the worker ticket.

    Existing ``result_seen_at`` values are upgraded in place without changing their first
    timestamp. Repeated fetches therefore replay one stable claim instead of moving the
    consumption boundary forward.
    """

    if not isinstance(input_data, dict):
        return {}, {}, False
    updated = dict(input_data)
    metadata = dict(updated.get("metadata") if isinstance(updated.get("metadata"), dict) else {})
    if _coerce_text(metadata.get("source")) != DELEGATION_OBLIGATION_SOURCE:
        return updated, {}, False
    delegation = dict(metadata.get("delegation") if isinstance(metadata.get("delegation"), dict) else {})
    if delegation.get("track_in_parent_session") is not True:
        return updated, {}, False

    existing_claim = delegation.get(DELEGATION_RESULT_CONSUMPTION_METADATA_KEY)
    existing_claim = dict(existing_claim) if isinstance(existing_claim, dict) else {}
    existing_seen_at = _coerce_text(delegation.get("result_seen_at"))
    existing_claimed_at = _coerce_text(existing_claim.get("claimed_at"))
    marker = existing_seen_at or existing_claimed_at or claimed_at or _now_iso()
    claim = {
        "version": DELEGATION_RESULT_CONSUMPTION_VERSION,
        "state": "consumed",
        "claimed_at": marker,
        "claim_owner": "delegated_worker_ticket",
        "claim_source": "ai_network.fetch_result",
    }
    for key in ("disposition", "continuation_execution_id", "continuation_status"):
        value = existing_claim.get(key)
        if value not in (None, ""):
            claim[key] = value

    changed = bool(
        delegation.get("result_seen_at") != marker
        or existing_claim != claim
        or delegation.get("last_checked_at") in (None, "")
    )
    delegation["result_seen_at"] = marker
    delegation.setdefault("last_checked_at", marker)
    delegation[DELEGATION_RESULT_CONSUMPTION_METADATA_KEY] = claim
    metadata["delegation"] = delegation
    updated["metadata"] = metadata
    return updated, dict(claim), changed


def apply_delegation_result_consumption_disposition(
    input_data: Any,
    *,
    disposition: str,
    continuation_execution_id: Any | None = None,
    continuation_status: Any | None = None,
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    """Bind the first consumption claim to its race-safe continuation disposition."""

    updated, claim, changed = apply_delegation_result_consumption_claim(input_data)
    if not claim:
        return updated, {}, changed
    metadata = dict(updated.get("metadata") if isinstance(updated.get("metadata"), dict) else {})
    delegation = dict(metadata.get("delegation") if isinstance(metadata.get("delegation"), dict) else {})
    current = dict(
        delegation.get(DELEGATION_RESULT_CONSUMPTION_METADATA_KEY)
        if isinstance(delegation.get(DELEGATION_RESULT_CONSUMPTION_METADATA_KEY), dict)
        else claim
    )
    existing_disposition = _coerce_text(current.get("disposition"))
    normalized_disposition = _coerce_text(disposition)
    if existing_disposition:
        return updated, current, changed
    if not normalized_disposition:
        raise ValueError("delegation result consumption disposition is required")
    current["disposition"] = normalized_disposition
    continuation_id = _coerce_uuid_text(continuation_execution_id)
    if continuation_id:
        current["continuation_execution_id"] = continuation_id
    normalized_status = _coerce_text(continuation_status)
    if normalized_status:
        current["continuation_status"] = normalized_status.lower()
    delegation[DELEGATION_RESULT_CONSUMPTION_METADATA_KEY] = current
    metadata["delegation"] = delegation
    updated["metadata"] = metadata
    return updated, dict(current), True


def apply_delegation_result_seen_marker(input_data: Any, *, seen_at: str | None = None) -> tuple[dict[str, Any], bool]:
    """Compatibility writer for the canonical immutable result-consumption claim."""

    updated, _claim, changed = apply_delegation_result_consumption_claim(
        input_data,
        claimed_at=seen_at,
    )
    return updated, changed


def apply_delegation_last_checked_marker(input_data: Any, *, checked_at: str | None = None) -> tuple[dict[str, Any], bool]:
    if not isinstance(input_data, dict):
        return {}, False
    updated = dict(input_data)
    metadata = dict(updated.get("metadata") if isinstance(updated.get("metadata"), dict) else {})
    if _coerce_text(metadata.get("source")) != DELEGATION_OBLIGATION_SOURCE:
        return updated, False
    delegation = dict(metadata.get("delegation") if isinstance(metadata.get("delegation"), dict) else {})
    if delegation.get("track_in_parent_session") is not True:
        return updated, False
    marker = checked_at or _now_iso()
    changed = delegation.get("last_checked_at") != marker
    delegation["last_checked_at"] = marker
    metadata["delegation"] = delegation
    updated["metadata"] = metadata
    return updated, changed


def apply_delegation_parent_completion_report_delivery_marker(
    input_data: Any,
    *,
    delivered_at: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Mark that the auto-wake parent completion report was published.

    This is intentionally not `result_seen_at` or parent-context application:
    the parent has not consumed the worker result just because the runtime
    published a wake surface. Publication alone never suppresses replay, fetch,
    or unchecked recovery projection.
    """

    if not isinstance(input_data, dict):
        return {}, False
    updated = dict(input_data)
    metadata = dict(updated.get("metadata") if isinstance(updated.get("metadata"), dict) else {})
    if _coerce_text(metadata.get("source")) != DELEGATION_OBLIGATION_SOURCE:
        return updated, False
    delegation = dict(metadata.get("delegation") if isinstance(metadata.get("delegation"), dict) else {})
    if delegation.get("track_in_parent_session") is not True:
        return updated, False
    marker = delivered_at or _now_iso()
    changed = delegation.get("parent_completion_report_published_at") != marker
    delegation["parent_completion_report_published_at"] = marker
    metadata["delegation"] = delegation
    updated["metadata"] = metadata
    return updated, changed


def apply_delegation_parent_completion_report_applied_marker(
    input_data: Any,
    *,
    applied_at: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Mark that a published worker_fact was durably applied to parent context.

    Publication/wake and parent-context application are separate crash boundaries.
    Only this applied receipt may suppress replay, unchecked recovery projection,
    or a later explicit fetch. Legacy publication-only tickets remain unread.
    """

    if not isinstance(input_data, dict):
        return {}, False
    updated = dict(input_data)
    metadata = dict(updated.get("metadata") if isinstance(updated.get("metadata"), dict) else {})
    if _coerce_text(metadata.get("source")) != DELEGATION_OBLIGATION_SOURCE:
        return updated, False
    delegation = dict(metadata.get("delegation") if isinstance(metadata.get("delegation"), dict) else {})
    if delegation.get("track_in_parent_session") is not True:
        return updated, False
    existing_marker = _coerce_text(delegation.get("parent_completion_report_applied_at"))
    if existing_marker and applied_at is None:
        return updated, False
    marker = applied_at or _now_iso()
    changed = existing_marker != marker
    delegation["parent_completion_report_applied_at"] = marker
    metadata["delegation"] = delegation
    updated["metadata"] = metadata
    return updated, changed


def delegation_parent_worker_fact_delivered(input_data: Any) -> bool:
    """Return true only after the worker_fact was applied to parent context."""

    delegation = extract_delegation_obligation_metadata(input_data)
    return bool(_coerce_text(delegation.get("parent_completion_report_applied_at")))


def _resolve_parent_session_id_from_state(state: Any) -> str:
    delegation = extract_delegation_obligation_metadata(getattr(state, "input_data", None))
    return _coerce_uuid_text(delegation.get("parent_session_id"))


def _build_delegated_worker_activity_status(
    *,
    execution_status: str,
    result_seen_at: str,
    parent_completion_report_applied_at: str = "",
) -> str:
    if execution_status in _ACTIVE_STATUSES or not execution_status:
        return "processing"
    if execution_status not in _TERMINAL_STATUSES:
        return "processing_stale"
    seen_suffix = "seen" if result_seen_at else "delivered" if parent_completion_report_applied_at else "unread"
    if execution_status == str(ExecutionStatus.COMPLETED):
        return f"completed_{seen_suffix}"
    if execution_status == str(ExecutionStatus.FAILED):
        return f"failed_{seen_suffix}"
    if execution_status in {str(ExecutionStatus.INTERRUPTED), str(ExecutionStatus.TIMEOUT)}:
        return f"cancelled_{seen_suffix}"
    return f"terminal_{seen_suffix}"



def _extract_worker_fact_continuation_linkage(state: Any) -> dict[str, Any]:
    input_data = getattr(state, "input_data", None)
    metadata = input_data.get("metadata") if isinstance(input_data, dict) else None
    linkage = (
        metadata.get(_TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY)
        if isinstance(metadata, dict)
        else None
    )
    return dict(linkage) if isinstance(linkage, dict) else {}


def _apply_delegated_worker_coordination_projection(
    *,
    item: dict[str, Any],
    delegation: dict[str, Any],
    continuation_state: Any | None = None,
) -> None:
    parent_disposition = _coerce_text(delegation.get("parent_disposition")).lower()
    evidence_cohort = delegation.get("evidence_cohort")
    cohort_linked = isinstance(evidence_cohort, dict) and bool(evidence_cohort)
    single_worker_yield = parent_disposition == "yield_until_result" and not cohort_linked

    item["parent_disposition"] = parent_disposition or None
    item["evidence_cohort"] = dict(evidence_cohort) if cohort_linked else None
    item["coordination_kind"] = (
        "evidence_cohort"
        if cohort_linked
        else ("single_worker_yield" if single_worker_yield else "independent")
    )

    marker_execution_id = _coerce_uuid_text(
        delegation.get("terminal_parent_worker_fact_continuation_execution_id")
    )
    marker_enqueued_at = _coerce_text(
        delegation.get("terminal_parent_worker_fact_continuation_enqueued_at")
    )
    continuation_status = ""
    continuation_admission: dict[str, Any] = {}
    continuation_linkage: dict[str, Any] = {}
    continuation_error_info: dict[str, Any] = {}
    continuation_execution_id = marker_execution_id
    continuation_updated_at = ""
    if continuation_state is not None:
        continuation_execution_id = _coerce_uuid_text(
            getattr(continuation_state, "execution_id", "")
        ) or marker_execution_id
        continuation_status = _coerce_text(
            getattr(continuation_state, "status", "")
        ).lower()
        continuation_admission = get_session_continuation_admission(continuation_state)
        continuation_linkage = _extract_worker_fact_continuation_linkage(continuation_state)
        raw_error_info = getattr(continuation_state, "error_info", None)
        continuation_error_info = dict(raw_error_info) if isinstance(raw_error_info, dict) else {}
        continuation_updated = getattr(continuation_state, "updated_at", None)
        continuation_updated_at = (
            continuation_updated.isoformat()
            if hasattr(continuation_updated, "isoformat")
            else _coerce_text(continuation_updated)
        )

    admission_state = _coerce_text(continuation_admission.get("state")).lower()
    queue_state = _coerce_text(continuation_admission.get("queue_state")).lower()
    continuation_error_code = _coerce_text(continuation_error_info.get("code"))
    continuation_recoverable = continuation_error_info.get("recoverable") is True
    continuation_enqueued_at = marker_enqueued_at or _coerce_text(
        continuation_admission.get("enqueued_at")
    )

    item.update(
        {
            "continuation_execution_id": continuation_execution_id or None,
            "continuation_enqueued_at": continuation_enqueued_at or None,
            "continuation_execution_status": continuation_status or None,
            "continuation_admission_state": admission_state or None,
            "continuation_queue_state": queue_state or None,
            "continuation_error_code": continuation_error_code or None,
            "continuation_recoverable": continuation_recoverable,
            "continuation_updated_at": continuation_updated_at or None,
        }
    )

    coordination_status: str | None = None
    if single_worker_yield:
        # The durable applied marker is written at continuation turn-start, before
        # the continuation execution necessarily reaches RUNNING or terminal.
        # Therefore an actual continuation row always owns lifecycle precedence.
        if continuation_state is not None:
            if admission_state == ADMISSION_STATE_SUPPRESSED:
                coordination_status = "closed"
            elif continuation_status == str(ExecutionStatus.RUNNING):
                coordination_status = "continuation_running"
            elif continuation_status == str(ExecutionStatus.COMPLETED):
                coordination_status = "result_applied"
            elif (
                continuation_status == str(ExecutionStatus.FAILED)
                and queue_state == QUEUE_STATE_ENQUEUE_FAILED
                and continuation_recoverable
                and continuation_error_code == _WORKER_FACT_CONTINUATION_ENQUEUE_FAILED_CODE
            ):
                coordination_status = "continuation_retrying"
            elif continuation_status in _TERMINAL_STATUSES:
                coordination_status = "closed"
            elif admission_state == ADMISSION_STATE_DEFERRED:
                coordination_status = "continuation_deferred"
            elif queue_state in {QUEUE_STATE_ENQUEUE_CLAIMED, QUEUE_STATE_ENQUEUED}:
                coordination_status = "continuation_queued"
            else:
                coordination_status = "continuation_deferred"
        elif bool(item.get("terminal")):
            if _coerce_text(item.get("parent_completion_report_applied_at")):
                coordination_status = "result_applied"
            elif marker_execution_id:
                coordination_status = "continuation_queued"
            else:
                coordination_status = "worker_result_available"
        else:
            coordination_status = "waiting_on_worker"

    item["coordination_status"] = coordination_status
    item["coordination_active"] = bool(
        coordination_status
        and coordination_status not in {"result_applied", "closed"}
    )
    if continuation_linkage:
        item["continuation_linkage"] = continuation_linkage


def project_delegated_worker_activity_from_state(
    state: Any,
    *,
    parent_session_id: UUID | str,
    include_seen_terminal: bool = True,
) -> dict[str, Any] | None:
    """Project one ExecutionState into a session activity worker item.

    This is a UI/activity projection. Unlike the unchecked worker prompt projection,
    it may include terminal workers that were already result_seen so Studio can show
    completed/seen worker topology without re-opening parent obligations.
    """

    input_data = getattr(state, "input_data", None)
    delegation = extract_delegation_obligation_metadata(input_data)
    if not delegation_tracking_enabled(input_data):
        return None

    expected_parent_session_id = _coerce_uuid_text(parent_session_id)
    actual_parent_session_id = _resolve_parent_session_id_from_state(state)
    if expected_parent_session_id and actual_parent_session_id != expected_parent_session_id:
        return None

    execution_status = _coerce_text(getattr(state, "status", ""))
    result_seen_at = _coerce_text(delegation.get("result_seen_at"))
    parent_completion_report_published_at = _coerce_text(delegation.get("parent_completion_report_published_at"))
    parent_completion_report_applied_at = _coerce_text(delegation.get("parent_completion_report_applied_at"))
    terminal = execution_status in _TERMINAL_STATUSES
    if terminal and result_seen_at and not include_seen_terminal:
        return None
    if terminal and parent_completion_report_applied_at and not include_seen_terminal:
        return None

    activity_status = _build_delegated_worker_activity_status(
        execution_status=execution_status,
        result_seen_at=result_seen_at,
        parent_completion_report_applied_at=parent_completion_report_applied_at,
    )
    ticket_id = _coerce_uuid_text(getattr(state, "execution_id", ""))
    session_id = _coerce_uuid_text(getattr(state, "session_id", ""))
    created_at = getattr(state, "created_at", None)
    updated_at = getattr(state, "updated_at", None)
    task_summary = _truncate_single_line(
        delegation.get("tracking_label")
        or delegation.get("task_summary")
        or (input_data.get("user_message") if isinstance(input_data, dict) else ""),
        max_chars=180,
    )

    auto_wake_expected = bool(delegation.get("await_notification"))
    wait_strategy = "auto_wake_no_poll" if auto_wake_expected else "single_long_fetch_if_required"

    item = {
        "ticket_id": ticket_id,
        "worker_ai_id": _coerce_uuid_text(delegation.get("target_ai_id") or getattr(state, "ai_instance_id", "")),
        "worker_name": _truncate_single_line(delegation.get("target_ai_name"), max_chars=80),
        "worker_session_id": session_id,
        "parent_session_id": actual_parent_session_id,
        "parent_execution_id": _coerce_uuid_text(delegation.get("parent_execution_id")),
        "status": activity_status,
        "execution_status": execution_status,
        "unread": bool(terminal and not result_seen_at and not parent_completion_report_applied_at),
        "terminal": bool(terminal),
        "delivered_via_worker_fact": bool(terminal and parent_completion_report_applied_at and not result_seen_at),
        "fetch_required": bool(terminal and not result_seen_at and not parent_completion_report_applied_at),
        "auto_wake_expected": auto_wake_expected,
        "wait_strategy": wait_strategy,
        "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else _coerce_text(created_at),
        "updated_at": updated_at.isoformat() if hasattr(updated_at, "isoformat") else _coerce_text(updated_at),
        "last_checked_at": _coerce_text(delegation.get("last_checked_at")),
        "result_seen_at": result_seen_at,
        "parent_completion_report_published_at": parent_completion_report_published_at,
        "parent_completion_report_applied_at": parent_completion_report_applied_at,
        "task_summary": task_summary,

        "parent_disposition": None,
        "evidence_cohort": None,
        "coordination_kind": "independent",
        "coordination_status": None,
        "coordination_active": False,
        "continuation_execution_id": None,
        "continuation_enqueued_at": None,
        "continuation_execution_status": None,
        "continuation_admission_state": None,
        "continuation_queue_state": None,
        "continuation_error_code": None,
        "continuation_recoverable": False,
        "continuation_updated_at": None,
    }
    _apply_delegated_worker_coordination_projection(
        item=item,
        delegation=delegation,
    )
    progress = build_delegated_worker_progress_from_state(state)
    if progress is not None:
        item["progress"] = progress
    notification = None
    if item["fetch_required"]:
        notification = _build_delegated_worker_result_notification(
            state=state,
            execution_status=execution_status,
        )
    if notification is not None:
        item["result_notification"] = notification
    return item


def project_unchecked_delegated_worker_from_state(
    state: Any,
    *,
    parent_session_id: UUID | str,
) -> dict[str, Any] | None:
    """Project one ExecutionState into a prompt/compaction-safe unchecked worker item."""

    item = project_delegated_worker_activity_from_state(
        state,
        parent_session_id=parent_session_id,
        include_seen_terminal=False,
    )
    if item is None:
        return None
    status_value = _coerce_text(item.get("status"))
    if status_value == "completed_unread":
        item["status"] = "terminal_unread"
    elif status_value in {"failed_unread", "cancelled_unread", "terminal_unread"}:
        item["status"] = "failed_unread"
    elif status_value in {"processing", "processing_stale"}:
        pass
    else:
        return None
    item.pop("unread", None)
    item.pop("terminal", None)
    item.pop("result_seen_at", None)
    item.pop("parent_completion_report_published_at", None)
    item.pop("parent_completion_report_applied_at", None)
    return item


async def _attach_worker_fact_continuation_states(
    *,
    db: Any,
    user_id: UUID,
    parent_session_id: UUID,
    items: list[dict[str, Any]],
) -> None:
    ticket_ids: list[str] = []
    items_by_ticket_id: dict[str, dict[str, Any]] = {}
    for item in items:
        if item.get("coordination_kind") != "single_worker_yield":
            continue
        ticket_id = _coerce_uuid_text(item.get("ticket_id"))
        if not ticket_id:
            continue
        ticket_ids.append(ticket_id)
        items_by_ticket_id[ticket_id] = item
    if not ticket_ids or db is None or not callable(getattr(db, "execute", None)):
        return

    result = await db.execute(
        select(ExecutionState).where(
            ExecutionState.user_id == user_id,
            ExecutionState.session_id == parent_session_id,
            ExecutionState.input_data["source"].as_string()
            == _TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
            ExecutionState.input_data["metadata"][
                _TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY
            ]["worker_execution_id"].as_string().in_(ticket_ids),
        )
    )
    scalars = result.scalars() if hasattr(result, "scalars") else None
    rows = list(scalars.all()) if scalars is not None and hasattr(scalars, "all") else []
    rows.sort(
        key=lambda state: (
            _coerce_utc_datetime(
                getattr(state, "updated_at", None) or getattr(state, "created_at", None)
            )
            or datetime.min.replace(tzinfo=UTC),
            _coerce_uuid_text(getattr(state, "execution_id", "")),
        ),
        reverse=True,
    )
    for state in rows:
        linkage = _extract_worker_fact_continuation_linkage(state)
        worker_execution_id = _coerce_uuid_text(linkage.get("worker_execution_id"))
        item = items_by_ticket_id.pop(worker_execution_id, None)
        if item is None:
            continue
        _apply_delegated_worker_coordination_projection(
            item=item,
            delegation={
                "parent_disposition": item.get("parent_disposition"),
                "evidence_cohort": item.get("evidence_cohort"),
                "terminal_parent_worker_fact_continuation_execution_id": item.get(
                    "continuation_execution_id"
                ),
                "terminal_parent_worker_fact_continuation_enqueued_at": item.get(
                    "continuation_enqueued_at"
                ),
            },
            continuation_state=state,
        )


async def _attach_worker_session_names(
    *,
    db: Any,
    items: list[dict[str, Any]],
) -> None:
    """Attach the delegated worker session topic/name without changing ticket ownership."""

    session_ids: list[UUID] = []
    for item in items:
        session_id_text = _coerce_uuid_text(item.get("worker_session_id"))
        if not session_id_text:
            continue
        try:
            session_ids.append(UUID(session_id_text))
        except (TypeError, ValueError):
            continue
    if not session_ids or db is None or not callable(getattr(db, "execute", None)):
        return

    result = await db.execute(
        select(ChatSession.session_id, ChatSession.name).where(ChatSession.session_id.in_(session_ids))
    )
    rows = result.all() if hasattr(result, "all") else []
    names_by_session_id = {
        _coerce_uuid_text(getattr(row, "session_id", row[0] if len(row) > 0 else "")): _truncate_single_line(
            getattr(row, "name", row[1] if len(row) > 1 else ""),
            max_chars=120,
        )
        for row in rows
    }
    for item in items:
        session_name = names_by_session_id.get(_coerce_uuid_text(item.get("worker_session_id")))
        if session_name:
            item["worker_session_name"] = session_name


async def _list_delegated_worker_items_for_session(
    *,
    db: Any,
    user_id: UUID,
    session_id: UUID,
    limit: int,
    scan_limit: int,
    include_seen_terminal: bool,
) -> list[dict[str, Any]]:
    if db is None or user_id is None or session_id is None or not callable(getattr(db, "execute", None)):
        return []

    bounded_limit = max(1, min(int(limit or DELEGATION_OBLIGATION_DEFAULT_DISPLAY_LIMIT), DELEGATION_OBLIGATION_MAX_DISPLAY_LIMIT))
    bounded_scan_limit = max(bounded_limit, min(int(scan_limit or DELEGATION_OBLIGATION_DEFAULT_SCAN_LIMIT), DELEGATION_OBLIGATION_MAX_SCAN_LIMIT))
    parent_session_id_text = _coerce_uuid_text(session_id)
    base_statement = select(ExecutionState).where(
        ExecutionState.user_id == user_id,
        ExecutionState.input_data["metadata"]["source"].as_string() == DELEGATION_OBLIGATION_SOURCE,
        ExecutionState.input_data["metadata"]["delegation"]["parent_session_id"].as_string()
        == parent_session_id_text,
    )
    history_statement = base_statement
    if not include_seen_terminal:
        result_seen_at = ExecutionState.input_data["metadata"]["delegation"]["result_seen_at"].as_string()
        delivered_at = ExecutionState.input_data["metadata"]["delegation"][
            "parent_completion_report_applied_at"
        ].as_string()
        history_statement = history_statement.where(
            or_(
                ~ExecutionState.status.in_(tuple(_TERMINAL_STATUSES)),
                and_(
                    ExecutionState.status.in_(tuple(_TERMINAL_STATUSES)),
                    or_(result_seen_at.is_(None), result_seen_at == ""),
                    or_(delivered_at.is_(None), delivered_at == ""),
                ),
            )
        )

    tracked_in_parent_session = _JsonBooleanTrue(
        ExecutionState.input_data,
        "metadata",
        "delegation",
        "track_in_parent_session",
    )

    # Projector parity applies to both independently bounded lanes. Filtering
    # malformed/missing tracking values after LIMIT can starve older valid
    # independent/history rows even though the Python projector rejects them.
    history_statement = history_statement.where(tracked_in_parent_session)
    yielded_disposition = ExecutionState.input_data["metadata"]["delegation"][
        "parent_disposition"
    ].as_string()
    evidence_cohort_text = ExecutionState.input_data["metadata"]["delegation"][
        "evidence_cohort"
    ].as_string()
    applied_at = ExecutionState.input_data["metadata"]["delegation"][
        "parent_completion_report_applied_at"
    ].as_string()

    continuation = aliased(ExecutionState)
    newer_continuation = aliased(ExecutionState)
    continuation_worker_id = continuation.input_data["metadata"][
        _TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY
    ]["worker_execution_id"].as_string()
    newer_continuation_worker_id = newer_continuation.input_data["metadata"][
        _TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY
    ]["worker_execution_id"].as_string()
    continuation_source = continuation.input_data["source"].as_string()
    newer_continuation_source = newer_continuation.input_data["source"].as_string()
    continuation_admission_state = continuation.input_data["metadata"][
        "session_continuation_admission"
    ]["state"].as_string()
    continuation_queue_state = continuation.input_data["metadata"][
        "session_continuation_admission"
    ]["queue_state"].as_string()
    continuation_error_code = continuation.error_info["code"].as_string()
    continuation_recoverable = _JsonBooleanTrue(
        continuation.error_info,
        "recoverable",
    )

    newer_same_scope_continuation = select(newer_continuation.execution_id).where(
        newer_continuation.user_id == continuation.user_id,
        newer_continuation.session_id == continuation.session_id,
        newer_continuation_source == _TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
        newer_continuation_worker_id == continuation_worker_id,
        or_(
            newer_continuation.updated_at > continuation.updated_at,
            and_(
                newer_continuation.updated_at == continuation.updated_at,
                cast(newer_continuation.execution_id, String)
                > cast(continuation.execution_id, String),
            ),
        ),
    ).correlate(continuation).exists()
    latest_active_continuation_worker_ids = select(continuation_worker_id).where(
        continuation.user_id == user_id,
        continuation.session_id == session_id,
        continuation_source == _TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
        continuation_worker_id.is_not(None),
        continuation_worker_id != "",
        ~newer_same_scope_continuation,
        or_(
            continuation_admission_state.is_(None),
            continuation_admission_state != ADMISSION_STATE_SUPPRESSED,
        ),
        or_(
            ~continuation.status.in_(tuple(_TERMINAL_STATUSES)),
            and_(
                continuation.status == str(ExecutionStatus.FAILED),
                continuation_queue_state == QUEUE_STATE_ENQUEUE_FAILED,
                continuation_error_code == _WORKER_FACT_CONTINUATION_ENQUEUE_FAILED_CODE,
                continuation_recoverable,
            ),
        ),
    )

    linked_continuation = aliased(ExecutionState)
    linked_continuation_worker_id = linked_continuation.input_data["metadata"][
        _TERMINAL_PARENT_WORKER_FACT_CONTINUATION_METADATA_KEY
    ]["worker_execution_id"].as_string()
    any_actual_continuation = select(linked_continuation.execution_id).where(
        linked_continuation.user_id == user_id,
        linked_continuation.session_id == session_id,
        linked_continuation.input_data["source"].as_string()
        == _TERMINAL_PARENT_WORKER_FACT_CONTINUATION_SOURCE,
        linked_continuation_worker_id == cast(ExecutionState.execution_id, String),
    ).correlate(ExecutionState).exists()

    active_statement = base_statement.where(
        tracked_in_parent_session,
        yielded_disposition == "yield_until_result",
        # Projector parity: any non-empty evidence_cohort dict owns cohort
        # coordination, even if an older/malformed row lacks cohort_id.
        or_(
            evidence_cohort_text.is_(None),
            evidence_cohort_text == "",
            evidence_cohort_text == "{}",
        ),
        or_(
            ~ExecutionState.status.in_(tuple(_TERMINAL_STATUSES)),
            cast(ExecutionState.execution_id, String).in_(latest_active_continuation_worker_ids),
            and_(
                ExecutionState.status.in_(tuple(_TERMINAL_STATUSES)),
                or_(applied_at.is_(None), applied_at == ""),
                ~any_actual_continuation,
            ),
        ),
    )
    active_result = await db.execute(
        active_statement.order_by(
            ExecutionState.created_at.desc(),
            ExecutionState.execution_id.desc(),
        ).limit(bounded_scan_limit)
    )
    active_scalars = active_result.scalars() if hasattr(active_result, "scalars") else None
    active_rows = (
        list(active_scalars.all())
        if active_scalars is not None and hasattr(active_scalars, "all")
        else []
    )

    history_result = await db.execute(
        history_statement.order_by(
            ExecutionState.created_at.desc(),
            ExecutionState.execution_id.desc(),
        ).limit(bounded_scan_limit)
    )
    history_scalars = history_result.scalars() if hasattr(history_result, "scalars") else None
    history_rows = (
        list(history_scalars.all())
        if history_scalars is not None and hasattr(history_scalars, "all")
        else []
    )

    rows: list[Any] = []
    seen_execution_ids: set[str] = set()
    for state in [*active_rows, *history_rows]:
        execution_id = _coerce_uuid_text(getattr(state, "execution_id", ""))
        if not execution_id or execution_id in seen_execution_ids:
            continue
        seen_execution_ids.add(execution_id)
        rows.append(state)

    projected: list[dict[str, Any]] = []
    for state in rows:
        item = project_delegated_worker_activity_from_state(
            state,
            parent_session_id=session_id,
            include_seen_terminal=include_seen_terminal,
        )
        if item is not None:
            projected.append(item)
    await _attach_worker_fact_continuation_states(
        db=db,
        user_id=user_id,
        parent_session_id=session_id,
        items=projected,
    )
    # Preserve the DB's newest-first ordering inside each group, but do not let
    # recent independent/terminal history hide an older active coordination wait.
    projected.sort(key=lambda item: not bool(item.get("coordination_active")))
    projected = projected[:bounded_limit]
    await _attach_worker_session_names(db=db, items=projected)
    return projected


async def read_delegated_work_snapshot(
    *, db: Any, user_id: UUID, session_id: UUID,
    limit: int = DELEGATION_OBLIGATION_DEFAULT_DISPLAY_LIMIT,
) -> dict[str, Any]:
    """Read exact ticket counts plus a bounded current-session obligation window.

    ExecutionState is the ticket ledger, not an AI/session registry. Publication
    does not close unread work; only the existing seen/applied receipts do. No
    result body or elapsed wall clock is read into this projection, and no marker
    is written. Unknown states remain obligations rather than becoming zero.
    """
    import hashlib
    import json
    from sqlalchemy import case, func

    if db is None or user_id is None or session_id is None:
        raise ValueError("delegated work ledger scope unavailable")
    bounded_limit = max(1, min(int(limit), DELEGATION_OBLIGATION_MAX_DISPLAY_LIMIT))
    delegation = ExecutionState.input_data["metadata"]["delegation"]
    seen = delegation["result_seen_at"].as_string()
    applied = delegation["parent_completion_report_applied_at"].as_string()
    terminal = ExecutionState.status.in_(tuple(_TERMINAL_STATUSES))
    claim = delegation[DELEGATION_RESULT_CONSUMPTION_METADATA_KEY]
    consumed = func.coalesce(and_(
        claim["version"].as_string() == DELEGATION_RESULT_CONSUMPTION_VERSION,
        claim["state"].as_string() == "consumed",
        claim["claimed_at"].as_string().is_not(None),
        claim["claimed_at"].as_string() != "",
    ), False)
    unread = and_(terminal, or_(seen.is_(None), seen == ""), or_(applied.is_(None), applied == ""), ~consumed)
    active = ExecutionState.status.in_(tuple(_ACTIVE_STATUSES))
    auto = func.coalesce(_JsonBooleanTrue(ExecutionState.input_data, "metadata", "delegation", "await_notification"), False)
    scope = (
        ExecutionState.user_id == user_id,
        ExecutionState.input_data["metadata"]["source"].as_string() == DELEGATION_OBLIGATION_SOURCE,
        delegation["parent_session_id"].as_string() == _coerce_uuid_text(session_id),
        _JsonBooleanTrue(ExecutionState.input_data, "metadata", "delegation", "track_in_parent_session"),
        or_(~terminal, unread),
    )
    # Window aggregates precede LIMIT and share one statement snapshot with items.
    # Select metadata only, never final_output/error_info (result consumption owner).
    predicates = {
        "running": ExecutionState.status == str(ExecutionStatus.RUNNING),
        "queued": ExecutionState.status == str(ExecutionStatus.PENDING),
        "terminal_unread": unread,
        "failed": ExecutionState.status == str(ExecutionStatus.FAILED),
        "cancelled": ExecutionState.status.in_((str(ExecutionStatus.INTERRUPTED), str(ExecutionStatus.TIMEOUT))),
        "unknown": ~ExecutionState.status.in_(tuple(_ACTIVE_STATUSES | _TERMINAL_STATUSES)),
        "auto_wake_processing": and_(active, auto),
        "manual_recovery_processing": and_(active, ~auto),
    }
    rows = (await db.execute(select(
        ExecutionState.execution_id, ExecutionState.status, ExecutionState.input_data,
        ExecutionState.ai_instance_id, ExecutionState.session_id,
        ExecutionState.created_at, ExecutionState.updated_at,
        func.count().over().label("total"),
        *(func.sum(case((condition, 1), else_=0)).over().label(key) for key, condition in predicates.items()),
    ).where(*scope).order_by(
        case((unread, 0), else_=1), ExecutionState.created_at.desc(), ExecutionState.execution_id.desc(),
    ).limit(bounded_limit))).all()
    totals = {key: int(getattr(rows[0], key)) if rows else 0 for key in ("total", *predicates)}
    items = []
    for row in rows:
        item = project_unchecked_delegated_worker_from_state(row, parent_session_id=session_id)
        if item is None:
            continue
        items.append({key: item[key] for key in (
            "ticket_id", "worker_name", "task_summary", "status", "execution_status",
            "fetch_required", "auto_wake_expected", "wait_strategy",
        ) if key in item})
    for item in items:
        item["task_summary"] = _truncate_single_line(item.get("task_summary"), max_chars=140)
        item["worker_name"] = _truncate_single_line(item.get("worker_name"), max_chars=60)
        if item.get("fetch_required"):
            item["wait_strategy"] = "fetch_terminal_result"
    counts = {key: int(value) for key, value in totals.items()}
    snapshot = {
        "schema": "kait.delegated_work.v1", "state": "available",
        "scope": "current_parent_session", "counts": counts,
        "items": items, "omitted_count": max(0, counts["total"] - len(items)),
        "items_complete": counts["total"] == len(items), "counts_exact": True,
        "integration_status": "not_tracked",
        "must_review_before_final_answer": counts["terminal_unread"] > 0,
        "must_hold_dependent_final_answer": bool(counts["running"] or counts["queued"] or counts["unknown"]),
        "retrieval": "ai_network.open_tickets; ai_network.fetch_result(ticket_id) for unread; auto-wake active tickets: no polling",
    }
    # Pre-launch follow-ups have queue identities, not ticket identities yet.
    # Keep their exact count separate; running/launched queue rows are already
    # represented by ExecutionState and must never double-count delegated jobs.
    from kait_os_main.db_models.delegation_queue import DelegationQueueItem
    queue_rows = (await db.execute(select(
        DelegationQueueItem.queue_item_id, DelegationQueueItem.worker_ai_id,
        DelegationQueueItem.instruction, DelegationQueueItem.status,
        func.count().over().label("total"),
    ).where(
        DelegationQueueItem.user_id == user_id,
        DelegationQueueItem.parent_session_id == session_id,
        DelegationQueueItem.status.in_(("queued", "launching")),
        DelegationQueueItem.launched_ticket_id.is_(None),
    ).order_by(DelegationQueueItem.created_at, DelegationQueueItem.queue_item_id).limit(bounded_limit))).all()
    queue_count = int(queue_rows[0].total) if queue_rows else 0
    snapshot["queued_followups"] = {
        "count": queue_count,
        "items": [{"queue_item_id": str(row.queue_item_id), "worker_ai_id": str(row.worker_ai_id),
                   "status": row.status, "task": _truncate_single_line(row.instruction, max_chars=140)} for row in queue_rows],
        "omitted_count": max(0, queue_count - len(queue_rows)),
        "retrieval": "ai_network.list_queue",
    }
    snapshot["must_hold_dependent_final_answer"] |= queue_count > 0
    snapshot["waiting_owner_status"] = "not_in_ticket_ledger; do_not_infer_from_running_or_interrupted"
    snapshot["version"] = hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    return snapshot


async def find_latest_active_delegated_ticket_id_for_session(
    *,
    db: Any,
    user_id: UUID,
    session_id: UUID,
    target_ai_id: UUID | None = None,
) -> str | None:
    """Return the newest active ticket without using bounded display projections."""

    if db is None or user_id is None or session_id is None or not callable(getattr(db, "execute", None)):
        return None

    statement = select(ExecutionState.execution_id).where(
        ExecutionState.user_id == user_id,
        ExecutionState.input_data["metadata"]["source"].as_string() == DELEGATION_OBLIGATION_SOURCE,
        ExecutionState.input_data["metadata"]["delegation"]["parent_session_id"].as_string()
        == _coerce_uuid_text(session_id),

        _JsonBooleanTrue(
            ExecutionState.input_data,
            "metadata",
            "delegation",
            "track_in_parent_session",
        ),
        ExecutionState.status.in_(tuple(_ACTIVE_STATUSES)),
    )
    if target_ai_id is not None:
        statement = statement.where(ExecutionState.ai_instance_id == target_ai_id)
    result = await db.execute(
        statement.order_by(ExecutionState.created_at.desc(), ExecutionState.execution_id.desc()).limit(1)
    )
    ticket_id = result.scalar_one_or_none()
    return _coerce_uuid_text(ticket_id) or None


async def find_worker_session_delegation_caller_ai_id(
    *,
    db: Any,
    user_id: UUID,
    worker_session_id: UUID,
) -> str | None:
    """Return the caller AI that owns a delegated worker session, if recorded.

    The owner is the ``delegation.caller_ai_id`` of the newest delegation ticket
    that ran in this worker session (the continuation lane's latest ticket wins).
    Non-delegation sessions and legacy tickets without a recorded caller return
    ``None``; callers then keep the same-user scope. DB errors propagate so an
    object-level authorization check never fails open. The session is not
    required to have been created by a delegation: a person's ordinary session
    that once received an explicit delegation ticket is owned by that ticket's
    caller from then on (documented in the Delegation contract §7).
    """

    statement = (
        select(ExecutionState.input_data["metadata"]["delegation"]["caller_ai_id"].as_string())
        .where(
            ExecutionState.user_id == user_id,
            ExecutionState.session_id == worker_session_id,
            ExecutionState.input_data["metadata"]["source"].as_string() == DELEGATION_OBLIGATION_SOURCE,
            ExecutionState.input_data["metadata"]["delegation"]["caller_ai_id"].as_string().is_not(None),
            ExecutionState.input_data["metadata"]["delegation"]["caller_ai_id"].as_string() != "",
        )
        .order_by(ExecutionState.created_at.desc(), ExecutionState.execution_id.desc())
        .limit(1)
    )
    result = await db.execute(statement)
    return _coerce_uuid_text(result.scalar_one_or_none()) or None


async def list_delegated_worker_activity_for_session(
    *,
    db: Any,
    user_id: UUID,
    session_id: UUID,
    limit: int = DELEGATION_OBLIGATION_DEFAULT_DISPLAY_LIMIT,
    scan_limit: int = DELEGATION_OBLIGATION_DEFAULT_SCAN_LIMIT,
) -> list[dict[str, Any]]:
    """Return session-scoped delegated worker activity, including terminal seen workers."""

    return await _list_delegated_worker_items_for_session(
        db=db,
        user_id=user_id,
        session_id=session_id,
        limit=limit,
        scan_limit=scan_limit,
        include_seen_terminal=True,
    )


async def list_unchecked_delegated_workers_for_session(
    *,
    db: Any,
    user_id: UUID,
    session_id: UUID,
    limit: int = DELEGATION_OBLIGATION_DEFAULT_DISPLAY_LIMIT,
    scan_limit: int = DELEGATION_OBLIGATION_DEFAULT_SCAN_LIMIT,
) -> list[dict[str, Any]]:
    """Return session-scoped active or terminal-unread delegated worker obligations."""

    items = await _list_delegated_worker_items_for_session(
        db=db,
        user_id=user_id,
        session_id=session_id,
        limit=limit,
        scan_limit=scan_limit,
        include_seen_terminal=False,
    )
    for item in items:
        status_value = _coerce_text(item.get("status"))
        if status_value == "completed_unread":
            item["status"] = "terminal_unread"
        elif status_value in {"failed_unread", "cancelled_unread", "terminal_unread"}:
            item["status"] = "failed_unread"
        item.pop("unread", None)
        item.pop("terminal", None)
        item.pop("result_seen_at", None)
        item.pop("parent_completion_report_published_at", None)
        item.pop("parent_completion_report_applied_at", None)
    return items


async def mark_delegation_result_seen_for_user(
    *,
    db: Any,
    ticket_id: UUID,
    user_id: UUID,
    terminal: bool,
    commit: bool = False,
) -> dict[str, Any] | None:
    """Mark a delegated task as checked by its parent AI/user.

    Active tasks get last_checked_at only; terminal tasks get result_seen_at and disappear
    from unchecked worker projections.
    """

    if db is None or ticket_id is None or user_id is None or not callable(getattr(db, "execute", None)):
        return None

    if terminal:
        mutate = apply_delegation_result_seen_marker
        marker_kind = "result_seen_at"
    else:
        mutate = apply_delegation_last_checked_marker
        marker_kind = "last_checked_at"
    changed = await mutate_execution_input_data_for_user(
        db,
        execution_id=ticket_id,
        user_id=user_id,
        mutate=mutate,
    )
    if changed is not True:
        return None
    if commit:
        commit_fn = getattr(db, "commit", None)
        if callable(commit_fn):
            await commit_fn()
    return {
        "ticket_id": str(ticket_id),
        "marker": marker_kind,
        "terminal": bool(terminal),
    }


async def mark_delegation_parent_completion_report_applied_for_user(
    *,
    db: Any,
    ticket_id: UUID,
    user_id: UUID,
    commit: bool = False,
) -> dict[str, Any] | None:
    """Mark a delegated worker result as durably applied to parent model context.

    This is distinct from publication/wake and result_seen_at/fetch confirmation.
    It is written only after the worker_fact actor input is durable or reconciled
    from durable history.
    """

    if db is None or ticket_id is None or user_id is None or not callable(getattr(db, "execute", None)):
        return None

    changed = await mutate_execution_input_data_for_user(
        db,
        execution_id=ticket_id,
        user_id=user_id,
        mutate=apply_delegation_parent_completion_report_applied_marker,
    )
    if changed is not True:
        return None
    if commit:
        commit_fn = getattr(db, "commit", None)
        if callable(commit_fn):
            await commit_fn()
    return {
        "ticket_id": str(ticket_id),
        "marker": "parent_completion_report_applied_at",
        "terminal": True,
    }


async def mark_delegation_parent_completion_report_delivered_for_user(
    *,
    db: Any,
    ticket_id: UUID,
    user_id: UUID,
    commit: bool = False,
) -> dict[str, Any] | None:
    """Compatibility wrapper for the canonical applied-receipt writer."""

    return await mark_delegation_parent_completion_report_applied_for_user(
        db=db,
        ticket_id=ticket_id,
        user_id=user_id,
        commit=commit,
    )


def render_unchecked_delegated_workers_prompt_block(workers: list[dict[str, Any]] | None) -> str:
    items = [item for item in (workers or []) if isinstance(item, dict)]
    if not items:
        return ""

    lines = [
        '<unchecked_delegated_workers scope="current_session" semantics="active_or_terminal_unread_obligation">',
        "  <!-- Terminal notifications are worker-reported results, not independently verified facts. -->",
        "  <!-- Active tickets are exclusive worker-owned workstreams: do not redo, redelegate, or replace them merely because they are still running. -->",
        "  <!-- If a dependent conclusion needs an active result, that conclusion remains nonterminal. auto_wake_expected=true means do not poll; worker_fact will wake the Parent. -->",
    ]
    for item in items[:DELEGATION_OBLIGATION_DEFAULT_DISPLAY_LIMIT]:
        attrs: list[tuple[str, str]] = []
        for key in (
            "ticket_id",
            "worker_ai_id",
            "worker_name",
            "worker_session_id",
            "parent_execution_id",
            "status",
            "execution_status",
            "auto_wake_expected",
            "wait_strategy",
            "created_at",
            "last_checked_at",
        ):
            value = _coerce_text(item.get(key))
            if value:
                attrs.append((key, value))
        attr_text = " ".join(f"{key}={quoteattr(value)}" for key, value in attrs)
        summary = escape(_coerce_text(item.get("task_summary")))
        notification = item.get("result_notification") if isinstance(item.get("result_notification"), dict) else None
        if notification is not None:
            semantics = _coerce_text(notification.get("semantics")) or "worker_terminal_result_available_fetch_required"
            notification_attrs = f"{attr_text} semantics={quoteattr(semantics)}"
            result_owner = _coerce_text(notification.get("result_owner"))
            fetch_action = _coerce_text(notification.get("fetch_action"))
            if result_owner:
                notification_attrs += f" result_owner={quoteattr(result_owner)}"
            if fetch_action:
                notification_attrs += f" fetch_action={quoteattr(fetch_action)}"
            if bool(notification.get("result_available")):
                notification_attrs += ' result_available="true"'
            lines.append(f"  <delegated_worker_result_notification {notification_attrs}>")
            if summary:
                lines.append(f"    <task_summary>{summary}</task_summary>")
            lines.append("  </delegated_worker_result_notification>")
            continue
        if summary:
            lines.append(f"  <worker_task {attr_text}>{summary}</worker_task>")
        else:
            lines.append(f"  <worker_task {attr_text} />")
    lines.append("</unchecked_delegated_workers>")
    return "\n".join(lines)


def append_unchecked_delegated_workers_footer(summary: str, workers: list[dict[str, Any]] | None) -> str:
    items = [item for item in (workers or []) if isinstance(item, dict)]
    base = str(summary or "").strip()
    if not items:
        return base
    if "## Unchecked delegated workers" in base:
        return base

    lines = [
        "## Unchecked delegated workers",
        "The following delegated worker tasks are follow-up obligations, not verified facts. They are still active or reached a terminal state without parent confirmation. Active tasks remain exclusive worker-owned workstreams: do not duplicate or redelegate them. If a dependent conclusion needs an active result, keep it nonterminal; auto-wake tickets should not be polled.",
        "",
        "| ticket_id | worker | worker_ai_id | worker_session_id | status | wait_strategy | execution_status | created_at | task |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for item in items[:DELEGATION_OBLIGATION_DEFAULT_DISPLAY_LIMIT]:
        row = [
            _coerce_text(item.get("ticket_id")),
            _coerce_text(item.get("worker_name")),
            _coerce_text(item.get("worker_ai_id")),
            _coerce_text(item.get("worker_session_id")),
            _coerce_text(item.get("status")),
            _coerce_text(item.get("wait_strategy")),
            _coerce_text(item.get("execution_status")),
            _coerce_text(item.get("created_at")),
            _truncate_single_line(item.get("task_summary") or item.get("ticket_id"), max_chars=120),
        ]
        safe_row = [cell.replace("|", "\\|") for cell in row]
        lines.append("| " + " | ".join(safe_row) + " |")

    footer = "\n".join(lines).strip()
    return f"{base}\n\n---\n\n{footer}" if base else footer


__all__ = [
    "DELEGATION_OBLIGATION_STATE_KEY",
    "DELEGATION_RESULT_CONSUMPTION_METADATA_KEY",
    "DELEGATION_RESULT_CONSUMPTION_VERSION",
    "append_unchecked_delegated_workers_footer",
    "apply_delegation_last_checked_marker",
    "apply_delegation_parent_completion_report_delivery_marker",
    "apply_delegation_parent_completion_report_applied_marker",
    "apply_delegation_result_consumption_claim",
    "apply_delegation_result_consumption_disposition",
    "apply_delegation_result_seen_marker",
    "delegation_parent_worker_fact_delivered",
    "delegation_result_manually_consumed",
    "delegation_tracking_enabled",
    "get_delegation_result_consumption_claim",
    "extract_delegation_obligation_metadata",
    "find_latest_active_delegated_ticket_id_for_session",
    "list_delegated_worker_activity_for_session",
    "list_unchecked_delegated_workers_for_session",
    "mark_delegation_parent_completion_report_delivered_for_user",
    "mark_delegation_parent_completion_report_applied_for_user",
    "mark_delegation_result_seen_for_user",
    "project_delegated_worker_activity_from_state",
    "project_unchecked_delegated_worker_from_state",
    "render_unchecked_delegated_workers_prompt_block",
]
