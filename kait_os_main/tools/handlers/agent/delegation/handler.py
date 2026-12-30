from __future__ import annotations

import asyncio
import logging
import re
from contextlib import suppress
from typing import Any
from uuid import UUID, uuid4

import kait_os_main.contracts.worker_runtime as worker_runtime_contract
from kait_os_main.contracts.worker_runtime import (
    append_worker_result_contract_to_instruction,
    resolve_worker_definition,
    resolve_worker_lifecycle,
)
from kait_os_main.core.execution.delegation_events import (
    RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT,
)
from kait_os_main.core.execution.delegation_obligation import (
    build_delegated_worker_progress_from_state,
    delegation_parent_worker_fact_delivered,
    extract_delegation_obligation_metadata,
    find_worker_session_delegation_caller_ai_id,
    format_delegated_worker_progress_line,
    mark_delegation_result_seen_for_user,
)
from kait_os_main.core.execution.delegation_observability import (
    build_delegate_obs_context,
    emit_delegate_obs,
)
from kait_os_main.core.permissions.approval_policy import HITLInterrupt
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.ai.crud_cognitive_architecture import get_processor_unit
from kait_os_main.crud.chat import crud_chat_session
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.db_models.execution_state import ExecutionStatus
from kait_os_main.services.execution.delegation_admission import prepare_delegation_launch_admission
from kait_os_main.services.execution.delegation_evidence_cohort import (
    EvidenceCohortBinding,
    ensure_evidence_cohort_slot,
    normalize_evidence_cohort_request,
)
from kait_os_main.services.execution.delegation_state_events import publish_delegation_session_event
from kait_os_main.services.execution.execution_backend import enqueue_graph_execution
from kait_os_main.services.execution.owner_input_attestation import (
    OWNER_INPUT_ATTESTATION_PIPELINE_KEY,
    verify_finalized_owner_input_attestation_for_delegation,
)
from kait_os_main.services.execution.parent_session_snapshot_lifecycle import (
    PARENT_SESSION_SNAPSHOT_INPUT_KEY,
    capture_parent_session_snapshot_for_delegation,
)
from kait_os_main.services.execution.session_continuation_admission import (
    SYNC_WAIT_TIMEOUT_PROMOTION_ALREADY_TERMINAL,
    DelegationResultConsumptionClaimError,
    claim_delegation_result_consumption_for_user,
    promote_sync_wait_timeout_to_parent_notification,
)
from kait_os_main.services.system.config_provider import (
    AI_NETWORK_PARSED_ATTACHMENT_CHARS_DEFAULT,
    load_ai_network_config,
    resolve_ai_network_attachment_mode,
)
from kait_os_main.tools.handlers.agent.uuid_utils import parse_uuid_optional, parse_uuid_required
from kait_os_main.tools.handlers.common.coercion import coerce_bool, coerce_float, coerce_int
from kait_os_main.tools.handlers.common.hitl_preapproval import is_hitl_preapproved
from kait_os_main.utils.text_truncation import contains_omitted_chars_preview_marker

from ..network_policy import (
    ai_network_attachment_transport_caps,
    ai_network_cancel_denial,
    ai_network_policy_denial,
    ai_network_target_category_denial,
    require_ai_network_approval,
    tighten_attachment_transport_caps,
)
from ..network_projection import (
    project_ai_network_notify_delegate_result,
    project_wait_timeout_auto_wake_notice,
)
from .constants import (
    AI_NETWORK_CONTEXT_PROJECTION_CONTEXT_KEY,
    AI_NETWORK_CONTEXT_PROJECTION_NONE,
    AI_NETWORK_CONTEXT_PROJECTION_PARENT_SESSION_SNAPSHOT,
    AI_NETWORK_CONTEXT_PROJECTION_VALUES,
    AI_NETWORK_PARENT_DISPOSITION_CONTEXT_KEY,
    ASYNC_DELEGATION_LAUNCHED_MESSAGE,
    DEFAULT_ACTIVE_TOOL_FETCH_WAIT_CAP_SECONDS,
    DEFAULT_ACTIVE_TOOL_SYNC_WAIT_CAP_SECONDS,
    DEFAULT_AUTO_CONTINUE_MAX_ATTEMPTS,
    DEFAULT_POLL_INTERVAL_SECONDS,
    DEFAULT_SYNC_TIMEOUT_SECONDS,
    DEFAULT_TRACE_LIMIT,
    DEFAULT_WAIT_TIMEOUT_SECONDS,
    MAX_AUTO_CONTINUE_ATTEMPTS,
    MAX_TRACE_CURSOR,
    MAX_TRACE_LIMIT,
    SYNC_TIMEOUT_FALLBACK_STATUS,
)
from .dashboard import (
    build_observability_bundle,
    collect_live_trace_segments,
    recover_state_observability_from_recursion_checkpoints,
)
from .runtime import (
    WORKER_SESSION_STOPPED_BY_OWNER_CODE,
    AttachmentAdmissionError,
    admit_attachment_count,
    build_delegation_metadata,
    build_input_data,
    convert_attachments_from_paths,
    detect_incomplete_reason,
    extract_include_process_trace_flag,
    find_worker_session_restart_block,
    is_db_transaction_state_conflict,
    is_terminal_status,
    launch_delegation_execution,
    load_execution_for_user,
    load_execution_result_projection_for_user,
    load_parent_worker_fact_result_for_user,
    normalize_attachment_paths,
    request_delegation_ticket_cancel,
    resolve_caller_ai_identity,
    resolve_delegation_caller_ai_id,
    resolve_target_session_id,
    safe_db_rollback,
    update_delegation_result_delivery_primary_surface_for_user,
    verify_delegation_ticket_caller,
    wait_for_execution_state,
)
from .sanitizer import (
    build_delegation_summary,
    build_state_payload,
    extract_debug_payload,
    extract_output_text,
    is_tool_call_only_output,
    looks_like_failure_output_text,
    prune_redundant_debug_output_text,
    prune_redundant_output_text,
)

logger = logging.getLogger(__name__)

_DIRECT_PARENT_DISPOSITIONS = {"continue_independent", "yield_until_result"}

# Server-only launch parameters written by the delegation queue owner
# (services/execution/delegation_queue.py). They are honored only for a verified
# queue dispatch context and are re-carried across the isolated-DB re-entry.
_ATTACHMENT_MODE_FROZEN_PARAM = "_attachment_mode_frozen"
_ATTACHMENT_TRANSPORT_CAPS_FROZEN_PARAM = "_attachment_transport_caps_frozen"
_QUEUE_FROZEN_LAUNCH_PARAMS = (_ATTACHMENT_MODE_FROZEN_PARAM, _ATTACHMENT_TRANSPORT_CAPS_FROZEN_PARAM)


_SOURCE_DEPENDENT_REFERENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "video",
        re.compile(
            r"(?:(?:이|그|저|위|아래|해당|첨부(?:한)?|사용자가\s*(?:보낸|올린))\s*(?:유튜브\s*)?(?:영상|비디오|동영상)|(?:this|that|the|attached|uploaded)\s+(?:youtube\s+)?video|(?:video|clip)\s+(?:above|below))",
            re.IGNORECASE,
        ),
    ),
    (
        "image",
        re.compile(
            r"(?:(?:이|그|저|위|아래|해당|첨부(?:한)?|사용자가\s*(?:보낸|올린))\s*(?:이미지|사진|스크린샷)|첨부(?:한)?\s*(?:이미지|사진|스크린샷)?\s*\d+\s*(?:장|개)|(?:this|that|the|attached|uploaded)\s+(?:image|photo|screenshot)|(?:image|photo|screenshot)\s+(?:above|below))",
            re.IGNORECASE,
        ),
    ),
    (
        "document",
        re.compile(
            r"(?:(?:이|그|저|위|아래|해당|첨부(?:한)?|사용자가\s*(?:보낸|올린))\s*(?:문서|파일|PDF|HWPX?|DOCX?|PPTX?|XLSX?)|첨부(?:한)?\s*(?:문서|파일)?\s*\d+\s*(?:개|건)|(?:this|that|the|attached|uploaded)\s+(?:document|file|pdf|docx?|pptx?|xlsx?)|(?:document|file)\s+(?:above|below))",
            re.IGNORECASE,
        ),
    ),
    (
        "url",
        re.compile(
            r"(?:(?:이|그|저|위|아래|해당)\s*(?:URL|링크)|(?:this|that|the)\s+(?:url|link)|(?:url|link)\s+(?:above|below))",
            re.IGNORECASE,
        ),
    ),
)
_SOURCE_DEPENDENT_ACTION_PATTERN = re.compile(
    r"(?:분석|요약|검토|전사|OCR|편집|비교|확인|추출|읽어|읽고|봐줘|보고|결정|판단|평가|제안|설계|작성|도출|추천|같은|기준(?:으로)?|바탕(?:으로)?|토대(?:로)?|참조(?:하여|해서)?|analy[sz]e|summari[sz]e|review|transcribe|edit|compare|inspect|extract|read|decide|determine|evaluate|propose|design|draft|derive|recommend|based\s+on|using|like)",
    re.IGNORECASE,
)
_EXPLICIT_SOURCE_BINDING_PATTERN = re.compile(
    r"(?:https?://\S+|/files/\S+|/api/v1/\S+|(?<!\S)(?:[A-Za-z]:\\|/)[^\s]+|(?:asset|attachment|file)[-_ ]id\s*[:=]\s*\S+)",
    re.IGNORECASE,
)


def _detect_source_dependent_reference_kind(instruction: str) -> str | None:
    normalized = str(instruction or "").strip()
    if not normalized or not _SOURCE_DEPENDENT_ACTION_PATTERN.search(normalized):
        return None
    for reference_kind, pattern in _SOURCE_DEPENDENT_REFERENT_PATTERNS:
        if pattern.search(normalized):
            return reference_kind
    return None


def _instruction_has_explicit_source_binding(instruction: str) -> bool:
    return bool(_EXPLICIT_SOURCE_BINDING_PATTERN.search(str(instruction or "")))


def _attach_worker_machine_verdict(payload: dict[str, Any], *, expected: bool) -> None:
    worker_runtime_contract.attach_worker_machine_verdict(payload, expected=expected)


def _worker_machine_verdict_expected(input_data: Any) -> bool:
    return bool(worker_runtime_contract.worker_machine_verdict_expected(input_data))


_NON_AI_CONTEXT_ID_KEYS = ("user_id", "session_id", "processor_id", "current_processor_id", "execution_id")
_ISOLATED_DB_CONTEXT_KEY = "_delegate_task_isolated_db"
_DELEGATE_REQUEST_ID_CONTEXT_KEY = "_delegate_request_id"
# Carries the pre-projection request across the isolated-DB re-entry so the
# late ``ask`` approval shows the model's original arguments.
_DELEGATE_APPROVAL_SKELETON_CONTEXT_KEY = "_delegate_approval_skeleton_args"
_DEBUG_RESPONSE_MODE = "debug"
_COMPACT_RESPONSE_MODE = "compact"
_FETCH_DEBUG_FLAG_KEYS = (
    "include_orchestration_dashboard",
    "include_progress_details",
    "include_trace_segments",
    "include_low_signal",
    "include_output_text",
    "include_thinking_trace",
    "trace_include_details",
)
_DELEGATE_SYNC_DEBUG_FLAG_KEYS = (
    "include_process_trace",
    "include_output_text",
)
_DELEGATE_CONTINUATION_METADATA_PARAM_KEYS = frozenset({"continued_from_ticket_id"})

_WORKER_RUNTIME_PARAM_KEYS = frozenset(
    {
        "task_intent",
        "result_contract",
        # Legacy/direct callers may still send these. Keep them visible so
        # worker_runtime.py can reject unsupported fork/isolation explicitly.
        "delegation_mode",
        "isolation",
    }
)

_LEGACY_AUTO_CONTINUE_REQUESTED_PARAM = "_auto_continue_on_incomplete_requested_but_disabled"
_AUTO_CONTINUE_DISABLED_MESSAGE = (
    "Automatic delegated-worker continuation is disabled: fetch/delegate surfaces the incomplete "
    "terminal result, but only the caller/owner may explicitly launch a follow-up delegate_task."
)


def _disable_delegation_auto_continue(*, params: dict[str, Any], requested: bool) -> None:
    """Fail-close legacy auto-continuation so fetch/delegate never wake a worker by themselves."""
    if requested:
        params[_LEGACY_AUTO_CONTINUE_REQUESTED_PARAM] = True
    params["auto_continue_on_incomplete"] = False


def _attach_auto_continue_disabled_notice(
    *,
    payload: dict[str, Any],
    incomplete_reason: str | None,
) -> None:
    payload["continuation"] = {
        "triggered": False,
        "reason": "auto_continue_disabled",
        "incomplete_reason": incomplete_reason,
        "message": _AUTO_CONTINUE_DISABLED_MESSAGE,
    }


def _normalize_target_name(value: Any) -> str:
    return " ".join(str(value or "").split()).strip()


def _has_projection_value(value: Any) -> bool:
    return value not in (None, "", [])


def _merge_worker_fact_result_into_payload(
    *,
    payload: dict[str, Any],
    worker_fact_result: dict[str, Any] | None,
    verified_execution_projection: bool = False,
) -> None:
    if not isinstance(worker_fact_result, dict):
        return

    for key in ("success", "is_terminal"):
        value = worker_fact_result.get(key)
        if isinstance(value, bool):
            payload[key] = value

    status = worker_fact_result.get("status")
    if _has_projection_value(status):
        payload["status"] = str(status)

    revisions = worker_fact_result.get("prior_result_revisions")
    if isinstance(revisions, list) and revisions:
        payload["prior_result_revisions"] = revisions
    truncated = worker_fact_result.get("prior_result_revisions_window_truncated")
    if type(truncated) is bool:
        payload["prior_result_revisions_window_truncated"] = truncated

    for key in ("final_output", "error_info", "error", "incomplete", "incomplete_reason"):
        if key not in worker_fact_result:
            continue
        value = worker_fact_result.get(key)
        if key == "final_output" and (
            is_tool_call_only_output(value)
            or (contains_omitted_chars_preview_marker(value) and not verified_execution_projection)
        ):
            continue
        if _has_projection_value(value):
            payload[key] = value

    if _has_projection_value(payload.get("final_output")):
        payload.pop("output_text", None)
    elif "output_text" in worker_fact_result:
        value = worker_fact_result.get("output_text")
        if _has_projection_value(value):
            payload["output_text"] = value


def _attach_observer_recovery_metadata(
    *,
    payload: dict[str, Any],
    error_code: str,
    error_message: str,
    source: str,
) -> None:
    payload["observer_error"] = {
        "code": error_code,
        "message": error_message,
    }
    payload["recovery"] = {
        "source": source,
        "observer_failed": True,
    }
    if _has_projection_value(payload.get("final_output")):
        payload["message"] = (
            "Delegated worker output was recovered after the result observer failed. "
            "Use final_output as the worker result; observer_error describes the retrieval failure."
        )
    else:
        payload["message"] = (
            "Delegated worker ticket state was recovered after the result observer failed, "
            "but no final_output was available. If the task is incomplete, continue the worker session/ticket with '이어서'."
        )


async def _recover_completed_worker_payload_after_observer_failure(
    *,
    ticket_id: UUID | None,
    user_id: UUID | None,
    error_code: str,
    error_message: str,
) -> dict[str, Any] | None:
    if ticket_id is None or user_id is None:
        return None

    state = await load_execution_for_user(ticket_id=ticket_id, user_id=user_id)
    if state is None:
        return None

    payload = build_state_payload(
        state=state,
        include_process_trace=False,
        include_output_text=False,
    )

    source = "state_final_output" if _has_projection_value(payload.get("final_output")) else "none"
    if not _has_projection_value(payload.get("final_output")):
        worker_fact_result = await load_parent_worker_fact_result_for_user(
            ticket_id=ticket_id,
            user_id=user_id,
            state=state,
        )
        if isinstance(worker_fact_result, dict):
            _merge_worker_fact_result_into_payload(payload=payload, worker_fact_result=worker_fact_result)
            if _has_projection_value(payload.get("final_output")):
                source = "parent_worker_fact"

    if not _has_projection_value(payload.get("final_output")):
        execution_result_projection = await load_execution_result_projection_for_user(
            ticket_id=ticket_id,
            user_id=user_id,
            state=state,
        )
        if isinstance(execution_result_projection, dict):
            _merge_worker_fact_result_into_payload(payload=payload, worker_fact_result=execution_result_projection, verified_execution_projection=True)
            if _has_projection_value(payload.get("final_output")):
                source = "execution_projection"

    if not _has_projection_value(payload.get("final_output")):
        payload["continuation"] = {
            "triggered": False,
            "reason": "observer_failed_without_final_output",
            "message": "Worker output could not be recovered. Send '이어서' in the delegated session/ticket context to continue if the task is incomplete.",
        }
        source = "ticket_state"

    payload["success"] = True
    payload["ticket_id"] = str(ticket_id)
    _attach_observer_recovery_metadata(
        payload=payload,
        error_code=error_code,
        error_message=error_message,
        source=source,
    )
    payload["summary"] = build_delegation_summary(payload=payload)
    return payload


def _error(message: str, error_code: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"success": False, "error": message, "error_code": error_code}
    for key, value in extra.items():
        if value is not None:
            payload[key] = value
    return payload


def _is_hitl_preapproved(context: dict[str, Any], tool_name: str) -> bool:
    return is_hitl_preapproved(context, tool_name)


def _enforce_ai_network_action_policy(
    *,
    config: Any,
    action: str,
    params: dict[str, Any],
    context: dict[str, Any],
    approve: bool = True,
) -> tuple[str, str] | None:
    """Primitive envelope over the shared AI-network gate (network_policy.py).

    Deny decisions (dangerous_actions deny, master switch, the primitive's
    subsystem switch) run before the ``ask`` approval. ``approve=False`` runs
    only the deny decisions: delegate_task and fetch_delegation_result make
    their remaining deny verdicts (launch/attachment mode, target category,
    worker-session ownership, depth/cycle, cancel switch) first and then call
    ``_require_ai_network_action_approval`` last, so a request that would be
    rejected anyway is never shown to a person.
    """

    denial = ai_network_policy_denial(
        config,
        policy_key=action,
        denied_subject=f"action '{action}'",
        check_subsystem=True,
    )
    if denial is not None:
        return denial
    if approve:
        _require_ai_network_action_approval(
            config=config,
            action=action,
            skeleton_args=params,
            context=context,
        )
    return None


def _require_ai_network_action_approval(
    *,
    config: Any,
    action: str,
    skeleton_args: dict[str, Any],
    context: dict[str, Any],
) -> None:
    """The primitive's ``ask`` approval; always the last admission verdict."""

    require_ai_network_approval(
        config,
        context,
        policy_key=action,
        skeleton_args=skeleton_args,
        approval_subject=f"action '{action}'",
    )


def _coerce_positive_capped_int(value: Any, *, default: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(1, min(parsed, max(1, int(maximum))))


def _parse_bounded_int(
    value: Any,
    *,
    field: str,
    default: int,
    minimum: int,
    maximum: int,
) -> tuple[int, str | None]:
    if value is None:
        return default, None
    if isinstance(value, bool):
        return default, f"{field} must be an integer"
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default, f"{field} must be an integer"
    if parsed < minimum or parsed > maximum:
        return default, f"{field} must be between {minimum} and {maximum}"
    return parsed, None


def _normalize_execution_mode_value(value: Any) -> str:
    mode = str(value or "sync").strip().lower()
    return "async" if mode == "auto" else mode


def _has_parent_execution_tool_linkage(context: dict[str, Any]) -> bool:
    return bool(str(context.get("execution_id") or "").strip()) and bool(
        str(context.get("tool_call_id") or "").strip()
    )


def _apply_active_tool_observer_wait_cap(
    *,
    params: dict[str, Any],
    context: dict[str, Any],
    timeout_key: str,
    cap_seconds: int,
    wait_mode_enabled: bool,
) -> bool:
    if not wait_mode_enabled or not _has_parent_execution_tool_linkage(context):
        return False
    cap_seconds = int(cap_seconds or 0)
    if cap_seconds <= 0:
        return False
    wait_forever_requested = coerce_bool(params.get("wait_forever"), default=False)
    requested_timeout_seconds = coerce_int(
        params.get(timeout_key),
        default=cap_seconds,
        minimum=1,
        maximum=3600,
    )
    if not wait_forever_requested and requested_timeout_seconds <= cap_seconds:
        return False

    params["wait_forever"] = False
    params[timeout_key] = cap_seconds
    return True


def _resolve_delegate_await_notification(
    *,
    params: dict[str, Any],
    context: dict[str, Any],
    execution_mode: str,
) -> bool:
    if params.get("await_notification") not in (None, ""):
        return coerce_bool(params.get("await_notification"), default=False)
    if execution_mode != "async":
        return False
    if coerce_bool(params.get("track_in_parent_session"), default=True) is False:
        return False
    return _has_parent_execution_tool_linkage(context)


def _apply_direct_ai_network_result_policy_to_params(
    *,
    params: dict[str, Any],
) -> tuple[str | None, tuple[str, str] | None]:
    """Honor ai_network facade result_policy when delegate_task is direct-bound.

    The public ai_network facade normally consumes result_policy/action/options
    before calling delegate_task. Some tool-host/direct-entry surfaces bind the
    same public ai_network schema to the primitive handler, so those public
    fields can arrive here unchanged. Normalize only that boundary, then leave
    output projection to the canonical network_projection SSOT.
    """

    action = str(params.get("action") or "").strip().lower()
    public_ai_network_delegate = action == "delegate"
    if public_ai_network_delegate:
        params.pop("action", None)
    elif "action" in params:
        return None, ("action은 delegate_task에서 지원하지 않습니다.", "invalid_action")

    raw_options = params.pop("options", None) if public_ai_network_delegate else None
    wait_requested = False
    if isinstance(raw_options, dict):
        raw_wait = raw_options.get("wait")
        wait_requested = raw_wait is not None and raw_wait is not False
        if isinstance(raw_wait, dict):
            timeout_seconds = raw_wait.get("timeout_seconds")
            if timeout_seconds not in (None, ""):
                params.setdefault("sync_timeout_seconds", timeout_seconds)
            if (
                str(raw_wait.get("mode") or "").strip().lower() == "until_complete"
                and timeout_seconds in (None, "")
            ):
                params.setdefault("wait_forever", True)
        elif raw_wait is True:
            timeout_seconds = raw_options.get("timeout_seconds")
            if timeout_seconds not in (None, ""):
                params.setdefault("sync_timeout_seconds", timeout_seconds)
            if (
                str(raw_options.get("mode") or "").strip().lower() == "until_complete"
                and timeout_seconds in (None, "")
            ):
                params.setdefault("wait_forever", True)
        else:
            if raw_options.get("timeout_seconds") not in (None, "") or raw_options.get("mode") not in (None, ""):
                wait_requested = True
                timeout_seconds = raw_options.get("timeout_seconds")
                if timeout_seconds not in (None, ""):
                    params.setdefault("sync_timeout_seconds", timeout_seconds)
                if (
                    str(raw_options.get("mode") or "").strip().lower() == "until_complete"
                    and timeout_seconds in (None, "")
                ):
                    params.setdefault("wait_forever", True)

    if "result_policy" not in params:
        if wait_requested:
            params["execution_mode"] = "sync"
            return "wait", None
        if not public_ai_network_delegate:
            return None, None
        params["execution_mode"] = "async"
        params.setdefault("track_in_parent_session", True)
        params.setdefault("await_notification", True)
        return "notify", None

    raw_policy = params.pop("result_policy")
    policy = str(raw_policy or "").strip().lower()
    if wait_requested and policy in {"", "default", "notify", "background"}:
        # Public ai_network callers sometimes combine background with wait to
        # mean "launch but only wait briefly". Treat the wait request as the
        # stronger recovery contract instead of rejecting the launch, but keep
        # background's no-wake intent: a timed-out wait must not be promoted to
        # worker_fact auto-wake (explicit await_notification=false opt-out).
        if policy == "background":
            params.setdefault("await_notification", False)
        policy = "wait"
    if policy in {"", "default"}:
        if public_ai_network_delegate:
            params["execution_mode"] = "async"
            params.setdefault("track_in_parent_session", True)
            params.setdefault("await_notification", True)
            return "notify", None
        params["execution_mode"] = "sync"
        params.setdefault("track_in_parent_session", True)
        return "wait", None
    if policy == "notify":
        params["execution_mode"] = "async"
        params.setdefault("track_in_parent_session", True)
        params.setdefault("await_notification", True)
        return "notify", None
    if policy == "wait":
        params["execution_mode"] = "sync"
        return "wait", None
    if policy == "background":
        params["execution_mode"] = "async"
        params.setdefault("track_in_parent_session", False)
        params.setdefault("await_notification", False)
        return "background", None

    return None, ("result_policy는 wait/notify/background 중 하나여야 합니다.", "invalid_result_policy")


def _apply_ai_network_delegation_policy_to_params(
    *,
    params: dict[str, Any],
    config: Any,
) -> tuple[str, str] | None:
    delegation = getattr(config, "delegation", None)
    if delegation is None:
        return None
    if not getattr(delegation, "enabled", True):
        return "AI_NETWORK_CONFIG disabled delegate_task.", "ai_network_delegation_disabled"

    force_execution_mode = getattr(delegation, "force_execution_mode", None)
    if force_execution_mode:
        params["execution_mode"] = force_execution_mode
    elif params.get("execution_mode") in (None, ""):
        params["execution_mode"] = getattr(delegation, "default_execution_mode", "sync")

    execution_mode = _normalize_execution_mode_value(params.get("execution_mode"))
    params["execution_mode"] = execution_mode
    allowed_modes = set(getattr(delegation, "allowed_execution_modes", []) or [])
    if execution_mode not in allowed_modes:
        return f"AI_NETWORK_CONFIG denied delegation execution_mode '{execution_mode}'.", "ai_network_execution_mode_denied"

    force_wait_forever = getattr(delegation, "force_wait_forever", None)
    if force_wait_forever is not None:
        params["wait_forever"] = bool(force_wait_forever)
    elif params.get("wait_forever") in (None, ""):
        params["wait_forever"] = bool(getattr(delegation, "default_wait_forever", False))

    default_sync_timeout = int(getattr(delegation, "default_sync_timeout_seconds", DEFAULT_SYNC_TIMEOUT_SECONDS))
    max_sync_timeout = int(getattr(delegation, "max_sync_timeout_seconds", 3600))
    params["sync_timeout_seconds"] = _coerce_positive_capped_int(
        params.get("sync_timeout_seconds"),
        default=default_sync_timeout,
        maximum=max_sync_timeout,
    )

    force_auto_continue = getattr(delegation, "force_auto_continue_on_incomplete", None)
    requested_auto_continue = coerce_bool(params.get("auto_continue_on_incomplete"), default=False)
    if force_auto_continue is not None:
        requested_auto_continue = requested_auto_continue or bool(force_auto_continue)
    elif params.get("auto_continue_on_incomplete") in (None, ""):
        requested_auto_continue = bool(getattr(delegation, "default_auto_continue_on_incomplete", False))
    _disable_delegation_auto_continue(params=params, requested=requested_auto_continue)

    params["max_auto_continue_attempts"] = _coerce_positive_capped_int(
        params.get("max_auto_continue_attempts"),
        default=DEFAULT_AUTO_CONTINUE_MAX_ATTEMPTS,
        maximum=int(getattr(delegation, "max_auto_continue_attempts", MAX_AUTO_CONTINUE_ATTEMPTS)),
    )

    requested_attachment_mode = params.get("attachment_mode")
    if "_attachment_mode_requested" in params:
        receipt_requested_attachment_mode = params.get("_attachment_mode_requested")
    else:
        receipt_requested_attachment_mode = requested_attachment_mode
    normalized_receipt_requested_mode = (
        str(receipt_requested_attachment_mode or "").strip().lower().replace("-", "_") or None
    )
    params["_attachment_mode_requested"] = normalized_receipt_requested_mode
    frozen_attachment_mode = coerce_bool(params.pop("_attachment_mode_frozen", False), default=False)
    effective_attachment_mode, attachment_mode_error = resolve_ai_network_attachment_mode(
        config,
        requested_attachment_mode,
        frozen=frozen_attachment_mode,
    )
    if attachment_mode_error == "invalid_attachment_mode":
        return "attachment_mode는 reference_first 또는 inline만 허용됩니다.", attachment_mode_error
    if attachment_mode_error is not None or effective_attachment_mode is None:
        return (
            f"AI_NETWORK_CONFIG denied delegation attachment_mode '{requested_attachment_mode}'.",
            attachment_mode_error or "ai_network_attachment_mode_denied",
        )
    params["attachment_mode"] = effective_attachment_mode
    # Queue rows freeze the caps of the use-site that admitted them; the current
    # caps still apply, so the stricter value wins (never widens).
    params["_attachment_transport_caps"] = tighten_attachment_transport_caps(
        ai_network_attachment_transport_caps(
            config,
            parsed_chars_default=AI_NETWORK_PARSED_ATTACHMENT_CHARS_DEFAULT,
        ),
        params.pop(_ATTACHMENT_TRANSPORT_CAPS_FROZEN_PARAM, None),
    )
    return None


def _apply_ai_network_fetch_policy_to_params(
    *,
    params: dict[str, Any],
    config: Any,
) -> tuple[str, str] | None:
    fetch = getattr(config, "fetch", None)
    if fetch is None:
        return None
    if not getattr(fetch, "enabled", True):
        return "AI_NETWORK_CONFIG disabled fetch_delegation_result.", "ai_network_fetch_disabled"

    if coerce_bool(params.get("request_cancel_if_processing"), default=False):
        cancel_denial = ai_network_cancel_denial(config)
        if cancel_denial is not None:
            return cancel_denial

    force_mark_seen = getattr(fetch, "force_mark_seen", None)
    if force_mark_seen is not None:
        params["mark_seen"] = bool(force_mark_seen)
    elif params.get("mark_seen") in (None, ""):
        params["mark_seen"] = bool(getattr(fetch, "default_mark_seen", True))

    force_wait_if_processing = getattr(fetch, "force_wait_if_processing", None)
    if force_wait_if_processing is not None:
        params["wait_if_processing"] = bool(force_wait_if_processing)
    elif params.get("wait_if_processing") in (None, ""):
        params["wait_if_processing"] = bool(getattr(fetch, "default_wait_if_processing", False))

    force_wait_forever = getattr(fetch, "force_wait_forever", None)
    if force_wait_forever is not None:
        params["wait_forever"] = bool(force_wait_forever)
    elif params.get("wait_forever") in (None, ""):
        params["wait_forever"] = bool(getattr(fetch, "default_wait_forever", False))

    params["wait_timeout_seconds"] = _coerce_positive_capped_int(
        params.get("wait_timeout_seconds"),
        default=int(getattr(fetch, "default_wait_timeout_seconds", DEFAULT_WAIT_TIMEOUT_SECONDS)),
        maximum=int(getattr(fetch, "max_wait_timeout_seconds", 3600)),
    )

    force_auto_continue = getattr(fetch, "force_auto_continue_on_incomplete", None)
    requested_auto_continue = coerce_bool(params.get("auto_continue_on_incomplete"), default=False)
    if force_auto_continue is not None:
        requested_auto_continue = requested_auto_continue or bool(force_auto_continue)
    elif params.get("auto_continue_on_incomplete") in (None, ""):
        requested_auto_continue = bool(getattr(fetch, "default_auto_continue_on_incomplete", False))
    _disable_delegation_auto_continue(params=params, requested=requested_auto_continue)

    params["max_auto_continue_attempts"] = _coerce_positive_capped_int(
        params.get("max_auto_continue_attempts"),
        default=DEFAULT_AUTO_CONTINUE_MAX_ATTEMPTS,
        maximum=int(getattr(fetch, "max_auto_continue_attempts", MAX_AUTO_CONTINUE_ATTEMPTS)),
    )
    return None


def _normalize_session_mode(*, raw_mode: Any) -> str | None:
    # Public contract: choose either a fresh independent session (new) or an explicit session_id.
    # Legacy auto is accepted as a safe alias for new during migration; latest is intentionally rejected.
    mode = str(raw_mode or "new").strip().lower()
    if mode == "auto":
        return "new"
    if mode in {"new", "explicit"}:
        return mode
    return None


def _resolve_response_mode(*, raw_mode: Any, debug_flags_enabled: bool) -> str:
    normalized = str(raw_mode or "").strip().lower()
    if normalized == _DEBUG_RESPONSE_MODE:
        return _DEBUG_RESPONSE_MODE
    if normalized in {"", _COMPACT_RESPONSE_MODE}:
        return _DEBUG_RESPONSE_MODE if debug_flags_enabled else _COMPACT_RESPONSE_MODE
    return ""


def _has_truthy_debug_flag(*, params: dict[str, Any], keys: tuple[str, ...]) -> bool:
    for key in keys:
        if coerce_bool(params.get(key), default=False):
            return True
    return False


def _normalize_worker_runtime_params(value: Any) -> tuple[dict[str, Any], tuple[str, str, dict[str, Any]] | None]:
    if value in (None, ""):
        return {}, None
    if not isinstance(value, dict):
        return (
            {},
            (
                "worker_runtime은 객체여야 합니다.",
                "invalid_worker_runtime",
                {"worker_runtime_type": type(value).__name__},
            ),
        )

    normalized = {str(key): item for key, item in value.items()}
    invalid_keys = sorted(key for key in normalized if key not in _WORKER_RUNTIME_PARAM_KEYS)
    if invalid_keys:
        return (
            {},
            (
                "worker_runtime contains unsupported keys. Supported keys are task_intent and result_contract.",
                "invalid_worker_runtime_key",
                {"invalid_worker_runtime_keys": invalid_keys},
            ),
        )
    return normalized, None


async def _detect_target_ai_id_misuse_from_db(
    *,
    db: Any,
    user_id: UUID,
    target_ai_id: UUID,
) -> str | None:
    """target_ai_id가 세션/프로세서/실행 ID로 오용된 경우를 감지한다."""

    if db is None or not callable(getattr(db, "execute", None)):
        return None

    try:
        session = await crud_chat_session.get_session(db, target_ai_id)
        session_user_id = parse_uuid_optional(getattr(session, "user_id", None)) if session is not None else None
        if session is not None and session_user_id == user_id:
            return "session_id"
    except Exception as exc:
        logger.debug("[AgentDelegate] target_ai_id session misuse probe skipped: %s", exc)

    try:
        processor = await get_processor_unit(db, target_ai_id)
        processor_user_id = parse_uuid_optional(getattr(processor, "user_id", None)) if processor is not None else None
        if processor is not None and processor_user_id == user_id:
            return "processor_id"
    except Exception as exc:
        logger.debug("[AgentDelegate] target_ai_id processor misuse probe skipped: %s", exc)

    try:
        state = await crud_execution_state.get_execution_state_for_user(db, target_ai_id, user_id)
        if state is not None:
            return "execution_id"
    except Exception as exc:
        logger.debug("[AgentDelegate] target_ai_id execution misuse probe skipped: %s", exc)

    return None


async def _resolve_target_ai_id_from_name(
    *,
    db: Any,
    user_id: UUID,
    target_name: str,
) -> tuple[UUID | None, str | None]:
    normalized_target_name = _normalize_target_name(target_name)
    if not normalized_target_name:
        return None, "target_name is empty"

    ai_instances = await crud_cognitive_architecture.list_ai_instances(db, user_id=user_id)
    normalized_query = normalized_target_name.casefold()

    exact_matches = [
        ai_instance
        for ai_instance in ai_instances
        if _normalize_target_name(getattr(ai_instance, "name", "")).casefold() == normalized_query
    ]
    if len(exact_matches) == 1:
        return getattr(exact_matches[0], "ai_instance_id", None), None

    partial_matches = [
        ai_instance
        for ai_instance in ai_instances
        if normalized_query in _normalize_target_name(getattr(ai_instance, "name", "")).casefold()
    ]
    unique_matches = exact_matches or partial_matches
    if len(unique_matches) == 1:
        return getattr(unique_matches[0], "ai_instance_id", None), None

    if len(unique_matches) > 1:
        candidates = ", ".join(
            f"{getattr(ai_instance, 'name', None) or getattr(ai_instance, 'ai_instance_id', '')}"
            for ai_instance in unique_matches[:5]
        )
        return None, (
            f"target_name '{normalized_target_name}' matched multiple AI instances. "
            f"Use target_ai_id or a more specific target_name. Candidates: {candidates}"
        )

    return None, (
        f"target_name '{normalized_target_name}' was not found. "
        "Use scan_intelligence_network or provide target_ai_id."
    )


async def _resolve_and_validate_delegate_target(
    *,
    db: Any,
    user_id: UUID,
    caller_ai_id: UUID | None,
    params: dict[str, Any],
    context: dict[str, Any],
) -> tuple[UUID | None, tuple[str, str] | None]:
    target_ai_id = parse_uuid_optional(params.get("target_ai_id"))
    target_name = _normalize_target_name(params.get("target_name"))
    if target_ai_id is None:
        if not target_name:
            return None, ("target_ai_id 또는 target_name이 필요합니다.", "missing_target_ai")
        target_ai_id, resolution_error = await _resolve_target_ai_id_from_name(
            db=db,
            user_id=user_id,
            target_name=target_name,
        )
        if target_ai_id is None:
            return None, (
                str(resolution_error or "target_name resolution failed"),
                "invalid_target_ai_name",
            )

    for non_ai_key in _NON_AI_CONTEXT_ID_KEYS:
        candidate = parse_uuid_optional(context.get(non_ai_key))
        if candidate is not None and candidate == target_ai_id:
            return None, (
                f"target_ai_id로 {non_ai_key}를 사용할 수 없습니다. "
                "scan_intelligence_network를 target_ai_id 없이 먼저 호출해 ai_instance_id를 사용하세요.",
                "invalid_target_ai_id",
            )
    if caller_ai_id is not None and caller_ai_id == target_ai_id:
        return None, (
            "target_ai_id로 현재 실행 중인 ai_instance_id를 사용할 수 없습니다. "
            "다른 AI를 선택하거나 scan_intelligence_network 결과에서 본인 ai_instance_id를 제외하세요.",
            "invalid_target_ai_id",
        )

    misuse_kind = await _detect_target_ai_id_misuse_from_db(
        db=db,
        user_id=user_id,
        target_ai_id=target_ai_id,
    )
    if misuse_kind is not None:
        return None, (
            f"target_ai_id에 {misuse_kind}를 사용할 수 없습니다. "
            "scan_intelligence_network를 target_ai_id 없이 호출해 실제 ai_instance_id를 사용하세요.",
            "invalid_target_ai_id",
        )
    return target_ai_id, None


def _validate_delegation_source_binding(
    *,
    instruction: str,
    attachment_paths: list[str],
) -> tuple[str | None, tuple[str, str, dict[str, Any]] | None]:
    source_reference_kind = _detect_source_dependent_reference_kind(instruction)
    if (
        source_reference_kind
        and not attachment_paths
        and not _instruction_has_explicit_source_binding(instruction)
    ):
        return source_reference_kind, (
            "위임 지시가 구체적 외부 대상을 참조하지만 worker가 해석할 URL, attachment, asset ID 또는 경로가 없습니다. "
            "대상을 instruction에 명시하거나 attachments로 전달하세요.",
            "delegation_source_required",
            {
                "failure_stage": "delegation_input_validation",
                "missing_requirements": ["source_reference"],
                "detected_reference_kind": source_reference_kind,
                "source_binding_status": "missing",
                "parent_context_inherited": False,
                "ticket_created": False,
                "next_action": "구체적인 URL/경로/asset ID를 instruction에 넣거나 attachments에 실제 소스를 추가한 뒤 다시 위임하세요.",
            },
        )
    return source_reference_kind, None


def _attach_wait_timeout_observation(
    *,
    payload: dict[str, Any],
    state: Any,
    timeout_seconds: int | None,
) -> None:
    """Attach one compact owner for timed-out wait progress and elapsed time."""

    observation: dict[str, Any] = {"timed_out": True}
    if isinstance(timeout_seconds, int) and timeout_seconds > 0:
        observation["waited_seconds"] = timeout_seconds
    progress = build_delegated_worker_progress_from_state(state)
    if progress is not None:
        observation["progress"] = progress
    payload["wait_observation"] = observation


async def delegate_task(
    params: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
    *,
    enqueue_execution_fn: Any | None = None,
) -> dict[str, Any]:
    params = dict(params or {})
    context = context or {}
    request_id = str(context.get(_DELEGATE_REQUEST_ID_CONTEXT_KEY) or uuid4())
    ticket_id_for_error: str | None = None

    def _delegate_error(message: str, error_code: str, **extra: Any) -> dict[str, Any]:
        return _error(message, error_code, request_id=request_id, ticket_id=ticket_id_for_error, **extra)

    direct_public_delegate = str(params.get("action") or "").strip().lower() == "delegate"
    direct_parent_disposition_present = direct_public_delegate and "parent_disposition" in params
    direct_result_policy, direct_policy_error = _apply_direct_ai_network_result_policy_to_params(params=params)
    if direct_policy_error is not None:
        return _delegate_error(*direct_policy_error)

    context_parent_disposition: str | None = None
    if AI_NETWORK_PARENT_DISPOSITION_CONTEXT_KEY in context:
        context_parent_disposition = str(
            context.get(AI_NETWORK_PARENT_DISPOSITION_CONTEXT_KEY) or ""
        ).strip().lower()
        if context_parent_disposition not in _DIRECT_PARENT_DISPOSITIONS:
            return _delegate_error(
                "검증된 ai_network parent_disposition 컨텍스트가 유효하지 않습니다.",
                "invalid_parent_disposition_context",
            )

    direct_parent_disposition: str | None = None
    direct_notify_wake_registered = False
    if "parent_disposition" in params:
        raw_parent_disposition = params.pop("parent_disposition")
        if not direct_parent_disposition_present:
            return _delegate_error(
                "parent_disposition은 public ai_network action=delegate 경계에서만 사용할 수 있습니다.",
                "parent_disposition_requires_ai_network_delegate",
            )
        direct_parent_disposition = str(raw_parent_disposition or "").strip().lower()
        if direct_parent_disposition not in _DIRECT_PARENT_DISPOSITIONS:
            return _delegate_error(
                "parent_disposition은 continue_independent/yield_until_result 중 하나여야 합니다.",
                "invalid_parent_disposition",
            )
        if direct_result_policy != "notify":
            return _delegate_error(
                "parent_disposition은 result_policy=notify에서만 사용할 수 있습니다.",
                "parent_disposition_requires_notify",
            )

    if (
        direct_parent_disposition is not None
        and context_parent_disposition is not None
        and direct_parent_disposition != context_parent_disposition
    ):
        return _delegate_error(
            "public 및 internal parent_disposition이 서로 충돌합니다.",
            "conflicting_parent_disposition",
        )

    effective_parent_disposition = direct_parent_disposition or context_parent_disposition
    if effective_parent_disposition is None and direct_result_policy == "notify":
        effective_parent_disposition = "continue_independent"

    def _project_direct_result(payload: dict[str, Any]) -> dict[str, Any]:
        projection_payload = dict(payload)
        if direct_result_policy == "notify" and direct_notify_wake_registered:
            projection_payload["wake_registered"] = True
        projected = project_ai_network_notify_delegate_result(
            projection_payload,
            result_policy=direct_result_policy,
            parent_disposition=effective_parent_disposition,
        )
        return dict(projected) if isinstance(projected, dict) else projection_payload

    db = context.get("db")
    if db is None:
        return _delegate_error("데이터베이스 세션이 필요합니다.", "missing_db")

    user_id = parse_uuid_optional(context.get("user_id"))
    if user_id is None:
        return _delegate_error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")

    trusted_execution_id_raw = params.pop("_trusted_execution_id", None)
    queue_item_id_raw = params.pop("_delegation_queue_item_id", None)
    trusted_execution_id: UUID | None = None
    queue_item_id: UUID | None = None
    if trusted_execution_id_raw is not None or queue_item_id_raw is not None:
        if not context.get("_delegation_queue_dispatch_source"):
            return _delegate_error(
                "trusted execution identity requires verified delegation queue context.",
                "trusted_execution_id_requires_queue_context",
            )
        trusted_execution_id = parse_uuid_optional(trusted_execution_id_raw)
        queue_item_id = parse_uuid_optional(queue_item_id_raw)
        if trusted_execution_id is None or queue_item_id is None:
            return _delegate_error(
                "delegation queue launch identity is invalid.",
                "invalid_delegation_queue_launch_identity",
            )

    # Admission-time freezes are server-owned queue launch parameters. A model
    # supplied value must never bypass allowed_attachment_modes, so honor them
    # only for a verified queue dispatch and carry them across isolated re-entry.
    if not context.get("_delegation_queue_dispatch_source"):
        for frozen_param in _QUEUE_FROZEN_LAUNCH_PARAMS:
            params.pop(frozen_param, None)
    queue_frozen_launch_params = {
        key: params[key] for key in _QUEUE_FROZEN_LAUNCH_PARAMS if key in params
    }

    caller_ai_id = resolve_delegation_caller_ai_id(context)
    evidence_cohort, evidence_cohort_error = normalize_evidence_cohort_request(
        params.get("evidence_cohort")
    )
    if evidence_cohort_error is not None:
        return _delegate_error(*evidence_cohort_error)

    ai_network_config = await load_ai_network_config(context)
    # The person approving an ``ask`` sees the request as the model made it,
    # before the use-site projection below rewrites launch parameters.
    carried_skeleton_args = context.get(_DELEGATE_APPROVAL_SKELETON_CONTEXT_KEY)
    approval_skeleton_args = (
        dict(carried_skeleton_args) if isinstance(carried_skeleton_args, dict) else dict(params)
    )
    policy_error = _enforce_ai_network_action_policy(
        config=ai_network_config,
        action="delegate_task",
        params=params,
        context=context,
        approve=False,
    )
    if policy_error is not None:
        return _delegate_error(*policy_error)
    policy_error = _apply_ai_network_delegation_policy_to_params(params=params, config=ai_network_config)
    if policy_error is not None:
        return _delegate_error(*policy_error)
    delegation_config = getattr(ai_network_config, "delegation", None)
    if _normalize_execution_mode_value(params.get("execution_mode")) == "sync":
        _apply_active_tool_observer_wait_cap(
            params=params,
            context=context,
            timeout_key="sync_timeout_seconds",
            cap_seconds=int(
                getattr(
                    delegation_config,
                    "active_tool_sync_wait_cap_seconds",
                    DEFAULT_ACTIVE_TOOL_SYNC_WAIT_CAP_SECONDS,
                )
            ),
            wait_mode_enabled=True,
        )

    target_name = _normalize_target_name(params.get("target_name"))
    target_ai_id, target_error = await _resolve_and_validate_delegate_target(
        db=db,
        user_id=user_id,
        caller_ai_id=caller_ai_id,
        params=params,
        context=context,
    )
    if target_error is not None:
        return _delegate_error(*target_error)
    if target_ai_id is None:
        return _delegate_error("target AI resolution returned no identity.", "invalid_target_ai_id")

    instruction = str(params.get("instruction") or "")
    if not instruction.strip():
        return _delegate_error("instruction은 필수입니다.", "missing_instruction")

    attachment_paths = normalize_attachment_paths(params.get("attachments"))
    source_reference_kind, source_binding_error = _validate_delegation_source_binding(
        instruction=instruction,
        attachment_paths=attachment_paths,
    )
    if source_binding_error is not None:
        error_message, error_code, error_detail = source_binding_error
        return _delegate_error(
            error_message,
            error_code,
            **error_detail,
        )

    requested_execution_mode = params.get("execution_mode") if "execution_mode" in params else None
    execution_mode = str(requested_execution_mode or "sync").strip().lower()
    if execution_mode == "auto":
        # Legacy alias kept only for migration; public schema exposes async/sync.
        execution_mode = "async"
    if execution_mode not in {"async", "sync"}:
        return _delegate_error("execution_mode는 async 또는 sync만 허용됩니다.", "invalid_execution_mode")

    session_mode = _normalize_session_mode(raw_mode=params.get("session_mode"))
    if session_mode is None:
        return _delegate_error("session_mode는 new 또는 explicit만 허용됩니다. latest는 모호하므로 지원하지 않습니다.", "invalid_session_mode")

    requested_session_id_raw = params.get("session_id")
    requested_session_id: UUID | None = None
    if session_mode == "explicit":
        try:
            requested_session_id = parse_uuid_required(requested_session_id_raw, "session_id")
        except ValueError:
            return _delegate_error("session_id는 유효한 UUID여야 합니다.", "invalid_session_id")
    else:
        # 계약 SSOT: session_id는 explicit 모드에서만 사용한다.
        # 모델이 임의 UUID를 과다 주입해도 new 경로는 실패하지 않도록 무시한다.
        requested_session_id = None

    requested_response_mode = params.get("response_mode")
    debug_flags_enabled = _has_truthy_debug_flag(params=params, keys=_DELEGATE_SYNC_DEBUG_FLAG_KEYS)
    response_mode = _resolve_response_mode(
        raw_mode=requested_response_mode,
        debug_flags_enabled=debug_flags_enabled,
    )
    if not response_mode:
        return _delegate_error("response_mode는 compact 또는 debug만 허용됩니다.", "invalid_response_mode")

    await_notification = _resolve_delegate_await_notification(
        params=params,
        context=context,
        execution_mode=execution_mode,
    )
    # An explicit await_notification=false is a durable opt-out from the sync
    # wait-timeout auto-wake promotion (e.g. background intent + bounded wait).
    wait_timeout_auto_wake_opted_out = params.get("await_notification") not in (
        None,
        "",
    ) and not coerce_bool(params.get("await_notification"), default=False)
    if await_notification and not _has_parent_execution_tool_linkage(context):
        return _delegate_error(
            "await_notification=true requires parent execution_id and tool_call_id linkage.",
            "parent_notification_requires_parent_linkage",
            failure_stage="delegation_linkage",
            required_context_keys=["execution_id", "tool_call_id"],
        )


    if caller_ai_id is None:
        return _delegate_error(
            "Delegation requires verified caller AI provenance in current_ai_id or ai_instance_id; "
            "the target AI must never be substituted as the caller actor.",
            "missing_caller_ai_provenance",
            failure_stage="delegation_identity",
            required_context_keys=["current_ai_id"],
            caller_actor_status="unknown",
        )

    evidence_cohort_binding: EvidenceCohortBinding | None = None
    evidence_parent_session_id: UUID | None = None
    evidence_parent_execution_id: UUID | None = None
    if evidence_cohort is not None:
        if execution_mode != "async" or not await_notification:
            return _delegate_error(
                "evidence_cohort는 result_policy=notify인 비동기 auto-wake 위임에서만 사용할 수 있습니다.",
                "invalid_evidence_cohort_delivery",
                failure_stage="evidence_cohort_validation",
            )
        evidence_parent_session_id = parse_uuid_optional(context.get("session_id"))
        evidence_parent_execution_id = parse_uuid_optional(context.get("execution_id"))
        if evidence_parent_session_id is None or evidence_parent_execution_id is None or caller_ai_id is None:
            return _delegate_error(
                "evidence_cohort requires UUID parent session_id, execution_id, and current_ai_id linkage.",
                "evidence_cohort_parent_linkage_required",
                failure_stage="evidence_cohort_validation",
                required_context_keys=["session_id", "execution_id", "current_ai_id"],
            )
        evidence_cohort_binding = EvidenceCohortBinding(
            cohort_id=UUID(evidence_cohort["cohort_id"]),
            slot_id=str(evidence_cohort["slot_id"]),
            required=bool(evidence_cohort["required"]),
        )
    worker_runtime_params, worker_runtime_error = _normalize_worker_runtime_params(params.get("worker_runtime"))
    if worker_runtime_error is not None:
        message, error_code, extra = worker_runtime_error
        return _delegate_error(
            message,
            error_code,
            failure_stage="worker_runtime_validation",
            **extra,
        )
    include_process_trace = response_mode == _DEBUG_RESPONSE_MODE and coerce_bool(
        params.get("include_process_trace"),
        default=False,
    )
    include_output_text = response_mode == _DEBUG_RESPONSE_MODE and coerce_bool(
        params.get("include_output_text"),
        default=False,
    )

    if not context.get(_ISOLATED_DB_CONTEXT_KEY) and hasattr(db, "sync_session") and hasattr(db, "execute"):
        isolated_context = dict(context)
        isolated_context[_ISOLATED_DB_CONTEXT_KEY] = True
        isolated_context[_DELEGATE_REQUEST_ID_CONTEXT_KEY] = request_id
        isolated_context[_DELEGATE_APPROVAL_SKELETON_CONTEXT_KEY] = approval_skeleton_args
        isolated_params = dict(params)
        if trusted_execution_id is not None and queue_item_id is not None:
            isolated_params["_trusted_execution_id"] = str(trusted_execution_id)
            isolated_params["_delegation_queue_item_id"] = str(queue_item_id)
        isolated_params.update(queue_frozen_launch_params)
        async with AsyncSessionLocal() as isolated_db:
            isolated_context["db"] = isolated_db
            return await delegate_task(
                params=isolated_params,
                context=isolated_context,
                enqueue_execution_fn=enqueue_execution_fn,
            )

    requested_context_projection = str(
        context.get(AI_NETWORK_CONTEXT_PROJECTION_CONTEXT_KEY)
        or AI_NETWORK_CONTEXT_PROJECTION_NONE
    ).strip().lower()
    if requested_context_projection not in AI_NETWORK_CONTEXT_PROJECTION_VALUES:
        return _delegate_error(
            "검증된 context projection 컨텍스트가 유효하지 않습니다.",
            "invalid_context_projection_context",
            failure_stage="context_projection_admission",
            ticket_created=False,
        )
    if requested_context_projection != AI_NETWORK_CONTEXT_PROJECTION_NONE:
        parent_session_id = parse_uuid_optional(context.get("session_id"))
        parent_execution_id = parse_uuid_optional(context.get("execution_id"))
        owner_input_boundary = context.get(OWNER_INPUT_ATTESTATION_PIPELINE_KEY)
        if (
            caller_ai_id is None
            or parent_session_id is None
            or parent_execution_id is None
            or not isinstance(owner_input_boundary, dict)
        ):
            return _delegate_error(
                "현재 Owner 입력의 durable provenance를 증명할 수 없습니다.",
                "current_owner_input_unproven",
                failure_stage="context_projection_admission",
                context_projection=requested_context_projection,
                ticket_created=False,
            )
        try:
            verified_owner_input_boundary = (
                await verify_finalized_owner_input_attestation_for_delegation(
                    db,
                    boundary=owner_input_boundary,
                    context_user_id=user_id,
                    context_ai_instance_id=caller_ai_id,
                    context_session_id=parent_session_id,
                    context_execution_id=parent_execution_id,
                )
            )
        except Exception as exc:
            logger.warning(
                "[AgentDelegate] Owner-input provenance verification failed: %s",
                exc,
            )
            return _delegate_error(
                "현재 Owner 입력의 durable provenance를 증명할 수 없습니다.",
                "current_owner_input_unproven",
                failure_stage="context_projection_admission",
                context_projection=requested_context_projection,
                ticket_created=False,
            )
        context = dict(context)
        context[OWNER_INPUT_ATTESTATION_PIPELINE_KEY] = verified_owner_input_boundary

    delegate_obs_context = build_delegate_obs_context(
        {
            "delegate_request_id": request_id,
            "requested_session_mode": session_mode,
            "execution_mode": execution_mode,
            "await_notification": await_notification,
            "caller_ai_id": caller_ai_id,
            "target_ai_id": target_ai_id,
            "user_id": user_id,
        },
        stage="launch",
        attachment_path_count=len(attachment_paths),
        response_mode=response_mode,
    )
    emit_delegate_obs(
        logger,
        "info",
        "delegate.launch.requested",
        delegate_obs_context,
        resolution_source="target_ai_id" if parse_uuid_optional(params.get("target_ai_id")) is not None else "target_name",
        target_name=target_name or None,
    )

    try:
        owned_target_ai = await crud_cognitive_architecture.get_ai_instance(db, target_ai_id, user_id=user_id)
        if owned_target_ai is None:
            return _delegate_error(
                "대상 AI를 찾을 수 없거나 접근 권한이 없습니다. scan_intelligence_network를 target_ai_id 없이 먼저 호출해 ai_instance_id를 확인하세요.",
                "target_ai_not_found",
            )
        target_denial = ai_network_target_category_denial(owned_target_ai, ai_network_config)
        if target_denial is not None:
            return _delegate_error(*target_denial)
        if session_mode == "explicit" and requested_session_id is not None:
            # Object-level authorization (OWASP API1): a worker session created by
            # one AI's delegation may only receive new turns from that AI. This is
            # the owner of the rule for every route that reuses a worker session
            # (raw delegate_task explicit, ai_network continue_ticket immediate,
            # queued follow-up launches); facade checks are only early errors.
            session_owner_ai_id = await find_worker_session_delegation_caller_ai_id(
                db=db,
                user_id=user_id,
                worker_session_id=requested_session_id,
            )
            session_owner_failure = verify_delegation_ticket_caller(
                {"caller_ai_id": session_owner_ai_id},
                caller_ai_id,
            )
            if session_owner_failure is not None:
                return _delegate_error(
                    "지정한 session_id는 다른 AI가 위임으로 만든 worker 세션이므로 이 AI가 새 턴을 넣을 수 없습니다. "
                    "자신이 만든 ticket이면 ai_network continue_ticket으로 이어가고, 아니면 session_mode=new로 새 세션을 위임하세요.",
                    session_owner_failure.error_code,
                    failure_stage="delegation_session_ownership",
                    session_id=str(requested_session_id),
                    ticket_created=False,
                    **session_owner_failure.details(),
                )

        # Delegation admission: depth, cycle, and (for a new worker session) an
        # early tree-concurrency check, before any attachment conversion, Parent
        # snapshot, or worker session is made. The authoritative concurrency
        # count runs under the tree mutex inside launch_delegation_execution,
        # after its busy and Owner-stop checks.
        # Owner: services/execution/delegation_admission.py.
        launch_admission, admission_rejection = await prepare_delegation_launch_admission(
            db,
            user_id=user_id,
            caller_ai_id=caller_ai_id,
            target_ai_id=target_ai_id,
            context=context,
            config=ai_network_config,
            worker_session_id=requested_session_id if session_mode == "explicit" else None,
            lane_succession=queue_item_id is not None,
            batch_binding=evidence_cohort_binding,
            parent_execution_id=evidence_parent_execution_id,
        )
        if admission_rejection is not None:
            if (
                session_mode == "explicit"
                and requested_session_id is not None
                and admission_rejection.retryable is False
            ):
                # Reusing a worker session: a person's stop outranks a final
                # limit verdict (both final; the stop is the reason to report),
                # the same order as the facade's route=queue. Read-only here;
                # the launch re-checks it under the worker-session mutex.
                restart_block = await find_worker_session_restart_block(
                    db,
                    session_id=requested_session_id,
                    user_id=user_id,
                    target_ai_id=target_ai_id,
                )
                if (
                    restart_block is not None
                    and restart_block.error_code == WORKER_SESSION_STOPPED_BY_OWNER_CODE
                ):
                    emit_delegate_obs(
                        logger,
                        "info",
                        "delegate.launch.worker_session_restart_blocked",
                        delegate_obs_context,
                        outcome="rejected",
                        error_code=restart_block.error_code,
                    )
                    return _delegate_error(
                        restart_block.message,
                        restart_block.error_code,
                        ticket_created=False,
                    )
            emit_delegate_obs(
                logger,
                "info",
                "delegate.launch.admission_rejected",
                delegate_obs_context,
                outcome="rejected",
                error_code=admission_rejection.error_code,
                admission_stage="precheck",
            )
            return _delegate_error(
                admission_rejection.message,
                admission_rejection.error_code,
                **admission_rejection.error_fields(),
            )

        target_ai_name = getattr(owned_target_ai, "name", None)
        target_ai_category = getattr(owned_target_ai, "category", None)
        worker_definition = resolve_worker_definition(
            name=getattr(owned_target_ai, "name", None),
            category=target_ai_category,
        )
        worker_lifecycle = resolve_worker_lifecycle(
            worker_definition=worker_definition,
            requested_execution_mode=execution_mode,
            await_notification=await_notification,
            task_intent=worker_runtime_params.get("task_intent"),
            delegation_mode=worker_runtime_params.get("delegation_mode"),
            isolation=worker_runtime_params.get("isolation"),
            result_contract=worker_runtime_params.get("result_contract"),
        )
        if not worker_lifecycle.allowed:
            return _delegate_error(
                worker_lifecycle.error_message or "worker lifecycle policy rejected delegation.",
                worker_lifecycle.error_code or "worker_lifecycle_rejected",
                failure_stage="worker_lifecycle",
                worker_lifecycle=worker_lifecycle.as_metadata(),
            )
        execution_mode = worker_lifecycle.execution_mode
        await_notification = worker_lifecycle.await_notification
        direct_notify_wake_registered = await_notification is True

        if effective_parent_disposition is not None and not (
            execution_mode == "async"
            and await_notification is True
            and coerce_bool(params.get("track_in_parent_session"), default=True)
        ):
            return _delegate_error(
                "parent_disposition은 durable notify delegation에서만 사용할 수 있습니다.",
                "parent_disposition_requires_notify",
            )
        attachment_transport_receipt: dict[str, Any] = {}
        attachment_transport_caps = params.get("_attachment_transport_caps")
        if not isinstance(attachment_transport_caps, dict):
            attachment_transport_caps = {}
        attachment_admission_kwargs: dict[str, Any] = {
            "attachment_mode": str(params.get("attachment_mode") or "inline"),
            "max_attachment_count": int(attachment_transport_caps.get("max_attachment_count") or 20),
            "max_attachment_bytes_per_file": int(
                attachment_transport_caps.get("max_attachment_bytes_per_file") or 50 * 1024 * 1024
            ),
            "max_total_attachment_bytes": int(
                attachment_transport_caps.get("max_total_attachment_bytes") or 100 * 1024 * 1024
            ),
            "max_inline_attachment_bytes": int(
                attachment_transport_caps.get("max_inline_attachment_bytes") or 50 * 1024 * 1024
            ),
            "max_parsed_attachment_chars": int(
                attachment_transport_caps.get("max_parsed_attachment_chars") or AI_NETWORK_PARSED_ATTACHMENT_CHARS_DEFAULT
            ),
        }

        def _attachment_admission_error(exc: AttachmentAdmissionError) -> dict[str, Any]:
            admission_detail = dict(exc.detail)
            rejection_receipt = admission_detail.get("receipt")
            if not isinstance(rejection_receipt, dict):
                rejection_receipt = attachment_transport_receipt
            rejection_receipt = dict(rejection_receipt)
            rejection_receipt["requested_mode"] = params.get("_attachment_mode_requested")
            rejection_receipt["max_parsed_attachment_chars"] = attachment_admission_kwargs[
                "max_parsed_attachment_chars"
            ]
            admission_detail["receipt"] = rejection_receipt
            return _delegate_error(
                str(exc),
                exc.error_code,
                failure_stage="attachment_admission",
                ticket_created=False,
                **admission_detail,
            )

        # The attachment count cap is I/O-free and final: the attachment owner
        # decides it here, before the approval, with its complete receipt.
        try:
            admit_attachment_count(
                attachment_paths,
                **attachment_admission_kwargs,
                receipt_sink=attachment_transport_receipt,
            )
        except AttachmentAdmissionError as exc:
            return _attachment_admission_error(exc)
        # Human approval (``ask``) is the last admission verdict: every deny
        # decision above (policy/launch/attachment mode, target category,
        # worker-session ownership, depth/cycle/early concurrency, worker
        # lifecycle, attachment count) has already run, so a person is never
        # asked to approve a launch that would be refused anyway. Nothing
        # durable exists yet.
        _require_ai_network_action_approval(
            config=ai_network_config,
            action="delegate_task",
            skeleton_args=approval_skeleton_args,
            context=context,
        )
        delegate_obs_context = build_delegate_obs_context(
            delegate_obs_context,
            execution_mode=execution_mode,
            await_notification=await_notification,
        )

        emit_delegate_obs(
            logger,
            "info",
            "delegate.launch.target_resolved",
            delegate_obs_context,
            target_ai_id=target_ai_id,
            worker_kind=worker_definition.worker_kind,
            task_intent=worker_lifecycle.task_intent,
            delegation_mode=worker_lifecycle.delegation_mode,
            isolation=worker_lifecycle.isolation,
            result_contract=worker_lifecycle.result_contract,
            outcome="success",
        )

        try:
            converted_attachments, skipped_attachments = await convert_attachments_from_paths(
                attachment_paths,
                context=context,
                **attachment_admission_kwargs,
                receipt_sink=attachment_transport_receipt,
            )
        except AttachmentAdmissionError as exc:
            return _attachment_admission_error(exc)
        if source_reference_kind and attachment_paths and not converted_attachments:
            return _delegate_error(
                "위임에 필요한 소스가 제공되었지만 worker 입력으로 해석 가능한 attachment가 하나도 없습니다.",
                "delegation_source_unavailable",
                failure_stage="attachment_resolution",
                detected_reference_kind=source_reference_kind,
                source_binding_status="unresolved",
                supplied_source_count=len(attachment_paths),
                accepted_source_count=0,
                skipped_attachments=skipped_attachments,
                parent_context_inherited=False,
                ticket_created=False,
                next_action="접근 가능한 /files attachment URL 또는 실제 로컬 파일 경로로 다시 요청하세요.",
            )

        parent_snapshot_session_id: UUID | None = None
        parent_session_snapshot: dict[str, Any] | None = None
        if (
            requested_context_projection
            == AI_NETWORK_CONTEXT_PROJECTION_PARENT_SESSION_SNAPSHOT
        ):
            parent_snapshot_session_id = parse_uuid_optional(context.get("session_id"))
            if parent_snapshot_session_id is None or caller_ai_id is None:
                raise RuntimeError(
                    "verified Parent-session snapshot lineage is missing"
                )
            if launch_admission is not None:
                # Lock order is tree root -> Parent snapshot scope -> worker
                # session. The snapshot takes the calling session's mutex and
                # holds it until the ticket commits, so the tree mutex comes
                # first: otherwise a worker delegating with a snapshot locks
                # worker -> root while the root reusing that worker session
                # locks root -> worker (a PostgreSQL deadlock). The launch
                # takes the tree mutex again; that is re-entrant.
                await launch_admission.lock_tree(db)
            try:
                parent_session_snapshot = await capture_parent_session_snapshot_for_delegation(
                    db,
                    user_id=user_id,
                    parent_session_id=parent_snapshot_session_id,
                    parent_ai_instance_id=caller_ai_id,
                )
            except Exception as exc:
                await safe_db_rollback(
                    db,
                    context="delegate_task.parent_session_snapshot_capture",
                )
                logger.warning(
                    "[AgentDelegate] Parent-session snapshot capture failed: %s",
                    exc,
                )
                return _delegate_error(
                    "Parent-session context snapshot을 안전하게 생성하지 못했습니다.",
                    "parent_session_snapshot_capture_failed",
                    failure_stage="context_projection_capture",
                    context_projection=requested_context_projection,
                    ticket_created=False,
                )

        resolved_session_id, resolved_session_mode = await resolve_target_session_id(
            db=db,
            user_id=user_id,
            target_ai_id=target_ai_id,
            instruction=instruction,
            session_mode=session_mode,
            requested_session_id=requested_session_id,
        )
        delegate_obs_context = build_delegate_obs_context(
            delegate_obs_context,
            session_id=resolved_session_id,
            resolved_session_mode=resolved_session_mode,
        )
        emit_delegate_obs(
            logger,
            "info",
            "delegate.launch.session_resolved",
            delegate_obs_context,
            outcome="success",
        )

        caller_ai_name, caller_ai_category = await resolve_caller_ai_identity(db, caller_ai_id)
        worker_instruction = append_worker_result_contract_to_instruction(
            instruction=instruction,
            worker_definition=worker_definition,
            lifecycle=worker_lifecycle,
        )
        metadata = build_delegation_metadata(
            caller_ai_id=caller_ai_id,
            caller_ai_name=caller_ai_name,
            caller_ai_category=caller_ai_category,
            target_ai_id=target_ai_id,
            target_ai_name=target_ai_name,
            target_ai_category=target_ai_category,
            include_process_trace=include_process_trace,
            requested_session_mode=resolved_session_mode,
            parent_session_id=str(context.get("session_id") or "").strip() or None,
            parent_execution_id=str(context.get("execution_id") or "").strip() or None,
            parent_tool_call_id=str(context.get("tool_call_id") or "").strip() or None,
            parent_processor_id=str(context.get("processor_id") or "").strip() or None,
            await_notification=await_notification,
            execution_mode=execution_mode,
            parent_disposition=effective_parent_disposition,
            track_in_parent_session=coerce_bool(params.get("track_in_parent_session"), default=True),
            tracking_label=str(params.get("tracking_label") or "").strip() or None,
            worker_definition=worker_definition.as_metadata(),
            worker_lifecycle=worker_lifecycle.as_metadata(),
            wait_timeout_auto_wake=(
                not wait_timeout_auto_wake_opted_out if execution_mode == "sync" else None
            ),
            lineage_summary=(
                launch_admission.lineage_summary() if launch_admission is not None else None
            ),
        )
        continuation_metadata = {
            key: str(params.get(key) or "").strip()
            for key in _DELEGATE_CONTINUATION_METADATA_PARAM_KEYS
            if str(params.get(key) or "").strip()
        }
        if continuation_metadata:
            metadata["delegation"]["continuation"] = continuation_metadata

        if evidence_cohort is not None:
            metadata["delegation"]["evidence_cohort"] = dict(evidence_cohort)

        attachment_transport_metadata = dict(attachment_transport_receipt)
        attachment_transport_metadata["requested_mode"] = params.get("_attachment_mode_requested")
        attachment_transport_metadata["max_parsed_attachment_chars"] = int(
            attachment_transport_caps.get("max_parsed_attachment_chars") or AI_NETWORK_PARSED_ATTACHMENT_CHARS_DEFAULT
        )
        metadata["delegation"]["attachment_transport"] = attachment_transport_metadata

        execution_id = trusted_execution_id or uuid4()
        ticket_id_for_error = str(execution_id)
        input_data = build_input_data(
            target_ai_id=target_ai_id,
            session_id=resolved_session_id,
            instruction=worker_instruction,
            attachments=converted_attachments,
            metadata=metadata,
        )
        if parent_session_snapshot is not None:
            input_data[PARENT_SESSION_SNAPSHOT_INPUT_KEY] = parent_session_snapshot
        from kait_os_main.core.execution.external_input_boundary import bind_child_boundary

        bind_child_boundary(input_data, context)

        async def _register_related_rows_before_commit(*, db: Any, execution_id: UUID) -> None:
            if launch_admission is not None:
                # The worker session's lineage row, in the ticket's transaction.
                await launch_admission.record(
                    db,
                    worker_session_id=resolved_session_id,
                    ticket_id=execution_id,
                )
            if queue_item_id is not None:
                from sqlalchemy import select

                from kait_os_main.db_models.delegation_queue import DelegationQueueItem

                queue_result = await db.execute(
                    select(DelegationQueueItem)
                    .where(
                        DelegationQueueItem.queue_item_id == queue_item_id,
                        DelegationQueueItem.user_id == user_id,
                        DelegationQueueItem.worker_session_id == resolved_session_id,
                        DelegationQueueItem.worker_ai_id == target_ai_id,
                        DelegationQueueItem.status == "launching",
                        DelegationQueueItem.launched_ticket_id.is_(None),
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                queue_item = queue_result.scalar_one_or_none()
                if queue_item is None:
                    raise RuntimeError("delegation queue launch identity was not durably claimed")
                queue_item.status = "running"
                queue_item.launched_ticket_id = execution_id
                queue_metadata = (
                    dict(queue_item.item_metadata)
                    if isinstance(queue_item.item_metadata, dict)
                    else {}
                )
                launch_identity = queue_metadata.get("launch_identity")
                if not isinstance(launch_identity, dict):
                    raise RuntimeError("delegation queue launch identity metadata is missing")
                launch_identity = dict(launch_identity)
                if str(launch_identity.get("execution_id") or "") != str(execution_id):
                    raise RuntimeError("delegation queue launch identity metadata mismatched")
                if str(launch_identity.get("contract") or "") != "delegation_queue_launch.v1":
                    raise RuntimeError("delegation queue launch identity contract mismatched")
                from kait_os_main.services.execution.delegation_queue import (
                    _queue_launch_execution_id,
                )

                if _queue_launch_execution_id(queue_item.queue_item_id) != execution_id:
                    raise RuntimeError("delegation queue launch identity was not deterministic")
                launch_identity["state"] = "running"
                queue_metadata["launch_identity"] = launch_identity
                queue_item.item_metadata = queue_metadata
                from sqlalchemy.orm.attributes import flag_modified

                flag_modified(queue_item, "item_metadata")

            if evidence_cohort_binding is None:
                return
            assert evidence_parent_session_id is not None
            assert evidence_parent_execution_id is not None
            assert caller_ai_id is not None
            await ensure_evidence_cohort_slot(
                db=db,
                user_id=user_id,
                parent_session_id=evidence_parent_session_id,
                parent_execution_id=evidence_parent_execution_id,
                parent_ai_instance_id=caller_ai_id,
                ticket_id=execution_id,
                worker_ai_id=target_ai_id,
                binding=evidence_cohort_binding,
            )

        delegate_obs_context = build_delegate_obs_context(
            delegate_obs_context,
            ticket_id=execution_id,
            child_execution_id=execution_id,
        )
        launch_result = await launch_delegation_execution(
            db=db,
            execution_id=execution_id,
            session_id=resolved_session_id,
            target_ai_id=target_ai_id,
            user_id=user_id,
            input_data=input_data,
            parent_snapshot_session_id=parent_snapshot_session_id,
            ai_name=getattr(owned_target_ai, "name", None),
            profile_image_url=getattr(owned_target_ai, "profile_image_url", None),
            create_execution_state_fn=crud_execution_state.create_execution_state,
            enqueue_execution_fn=enqueue_execution_fn or enqueue_graph_execution,
            update_execution_status_fn=crud_execution_state.update_execution_status,
            publish_session_event_fn=publish_delegation_session_event,

            after_create_before_commit_fn=_register_related_rows_before_commit,
            observability_context=delegate_obs_context,
            admission=launch_admission,
        )
        if not launch_result.success:
            # A refusal before create leaves only flushed, uncommitted work (a
            # new worker ChatSession, lock writes); discard it so no orphan
            # session survives. After an enqueue failure this is a no-op.
            await safe_db_rollback(db, context="delegate_task.launch_refused")
            launch_error_fields: dict[str, Any] = {}
            if launch_result.hint:
                launch_error_fields["hint"] = launch_result.hint
            if launch_result.retryable is not None:
                launch_error_fields["retryable"] = launch_result.retryable
            if launch_result.error_type:
                launch_error_fields["type"] = launch_result.error_type
            if launch_result.error_detail:
                launch_error_fields["error_detail"] = dict(launch_result.error_detail)
                launch_error_fields["failure_stage"] = "delegation_admission"
            if not launch_result.ticket_created:
                # Refused before the ticket row existed (busy follow-up, Owner
                # stop / approval wait, lock-block admission): there is nothing
                # to fetch_result or continue_ticket, so name no ticket.
                ticket_id_for_error = None
                launch_error_fields["ticket_created"] = False
            return _delegate_error(
                launch_result.error_message or "위임 실행 큐 등록에 실패했습니다.",
                launch_result.error_code or "delegate_failed",
                **launch_error_fields,
            )

        base_payload: dict[str, Any] = {
            "success": True,
            "request_id": request_id,
            "ticket_id": str(execution_id),
            "status": ExecutionStatus.PENDING,
            "execution_mode": execution_mode,
            "target_ai_id": str(target_ai_id),
            "session_id": str(resolved_session_id),
            "resolved_session_mode": resolved_session_mode,
            "input_receipt": {
                "contract": "explicit_delegation_input",
                "parent_context_inherited": parent_session_snapshot is not None,
                "source_binding_status": (
                    "explicit"
                    if converted_attachments or _instruction_has_explicit_source_binding(instruction)
                    else "not_required"
                ),
                "supplied_source_count": len(attachment_paths),
                "accepted_source_count": len(converted_attachments),
                "skipped_source_count": len(skipped_attachments),
                "attachment_transport": {
                    "requested_mode": attachment_transport_metadata["requested_mode"],
                    "effective_mode": attachment_transport_metadata.get("effective_mode"),
                    "reference_count": attachment_transport_metadata.get("reference_count", 0),
                    "inline_count": attachment_transport_metadata.get("inline_count", 0),
                    "inline_fallback_count": attachment_transport_metadata.get("inline_fallback_count", 0),
                    "fallback_reasons": attachment_transport_metadata.get("fallback_reasons", {}),
                    "admitted_bytes": attachment_transport_metadata.get("admitted_bytes", 0),
                    "inline_bytes": attachment_transport_metadata.get("inline_bytes", 0),
                    "caps": attachment_transport_metadata.get("caps", {}),
                    "max_parsed_attachment_chars": attachment_transport_metadata["max_parsed_attachment_chars"],
                    "admission": attachment_transport_metadata.get("admission", {}),
                },
            },
        }

        if evidence_cohort is not None:
            base_payload["evidence_cohort"] = {
                **dict(evidence_cohort),
                "registration": "durable",
                "completion_barrier": "all_required_slots_terminal_then_exactly_once_synthesis",
                "per_worker_parent_wake": False,
            }
        if execution_mode == "async":
            base_payload["message"] = ASYNC_DELEGATION_LAUNCHED_MESSAGE
            base_payload["wake_registered"] = bool(await_notification)
            if not await_notification:
                base_payload["next_step"] = "This background ticket is fire-and-forget and will not appear in open_tickets/list_tickets obligations; use fetch_result with the returned ticket_id to check completion."
        base_payload["summary"] = build_delegation_summary(payload=base_payload)
        if skipped_attachments:
            base_payload["skipped_attachments"] = skipped_attachments

        if execution_mode == "async":
            return _project_direct_result(base_payload)

        wait_forever = coerce_bool(params.get("wait_forever"), default=False)
        timeout_seconds = None if wait_forever else coerce_int(
            params.get("sync_timeout_seconds"),
            default=DEFAULT_SYNC_TIMEOUT_SECONDS,
            minimum=1,
            maximum=3600,
        )
        poll_interval_seconds = coerce_float(
            params.get("poll_interval_seconds"),
            default=DEFAULT_POLL_INTERVAL_SECONDS,
            minimum=0.1,
            maximum=10.0,
        )
        emit_delegate_obs(
            logger,
            "info",
            "delegate.wait.sync_started",
            delegate_obs_context,
            timeout_seconds=timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
        )

        original_db = db
        await db.commit()
        context["db"] = None
        db = None

        state, completed = await wait_for_execution_state(
            ticket_id=execution_id,
            user_id=user_id,
            timeout_seconds=timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
            observability_context=build_delegate_obs_context(delegate_obs_context, stage="launch", wait_origin="delegate_task_sync"),
        )
        if state is None:
            return _delegate_error("실행 상태를 찾을 수 없습니다.", "execution_not_found")

        wait_timeout_wake_registered = False
        # Why a timed-out wait did NOT become auto-wake (None when promoted or
        # when the wait completed). Surfaced to the model so the fetch guidance
        # is explained instead of contradicting the schema's auto-wake wording.
        wait_timeout_auto_wake_reason: str | None = None
        if not completed:
            emit_delegate_obs(
                logger,
                "warning",
                "delegate.wait.timeout",
                delegate_obs_context,
                timeout_seconds=timeout_seconds,
                poll_interval_seconds=poll_interval_seconds,
                status_after=str(getattr(state, "status", "") or ""),
                outcome="sync_timeout_fallback",
            )
            if _has_parent_execution_tool_linkage(context):
                # Eligibility is decided only by the promotion owner under the
                # worker terminal-mutation lock order; the handler merely skips
                # callers that can never be linked (bridge/direct).
                promotion = await promote_sync_wait_timeout_to_parent_notification(
                    ticket_id=execution_id,
                    user_id=user_id,
                )
                emit_delegate_obs(
                    logger,
                    "info",
                    "delegate.wait.timeout_promoted_to_notify",
                    delegate_obs_context,
                    **promotion.as_metadata(),
                )
                if promotion.outcome == SYNC_WAIT_TIMEOUT_PROMOTION_ALREADY_TERMINAL:
                    settled_state = await load_execution_for_user(ticket_id=execution_id, user_id=user_id)
                    if settled_state is not None and is_terminal_status(settled_state.status):
                        # The worker settled before promotion could lock the row:
                        # its result belongs to this direct tool result (the
                        # terminal transition saw the direct surface), so continue
                        # into the completed-result path below.
                        state = settled_state
                        completed = True
                wait_timeout_wake_registered = promotion.wake_registered
                if not wait_timeout_wake_registered:
                    wait_timeout_auto_wake_reason = str(promotion.reason or promotion.outcome)
            else:
                wait_timeout_auto_wake_reason = "no_parent_execution_linkage"

        if not completed:
            if not wait_timeout_wake_registered:
                await update_delegation_result_delivery_primary_surface_for_user(
                    db=original_db,
                    ticket_id=execution_id,
                    user_id=user_id,
                    expected_primary_surface=RESULT_DELIVERY_SURFACE_DIRECT_TOOL_RESULT,
                    reason="sync_timeout_fallback",
                )
            fallback_payload: dict[str, Any] = {
                "success": True,
                "request_id": request_id,
                "ticket_id": str(execution_id),
                "status": SYNC_TIMEOUT_FALLBACK_STATUS,
                "execution_mode": "sync",
                "wait_completed": False,
                "target_ai_id": str(target_ai_id),
                "session_id": str(resolved_session_id),
                "resolved_session_mode": resolved_session_mode,
                "background_status": str(state.status),
                "message": "Sync timeout reached; task is still running. Use fetch_delegation_result to keep waiting.",
                "wake_registered": wait_timeout_wake_registered,
                "input_receipt": dict(base_payload["input_receipt"]),
            }
            if skipped_attachments:
                fallback_payload["skipped_attachments"] = skipped_attachments
            _attach_wait_timeout_observation(
                payload=fallback_payload,
                state=state,
                timeout_seconds=timeout_seconds,
            )

            abort_on_timeout_requested = coerce_bool(params.get("abort_on_timeout"), default=False)
            if abort_on_timeout_requested:
                fallback_payload["abort_on_timeout"] = True
                fallback_payload["cancel_requested"] = False
                fallback_payload["cancel_interrupt_signalled"] = False
                fallback_payload["cancel_ignored_reason"] = "sync_timeout_no_longer_cancels_execution"
                fallback_payload["message"] = (
                    "Sync timeout reached; task is still running. "
                    "Deprecated observer-side cancellation is ignored because observer-side wait timeouts "
                    "must not cancel delegated execution. Use fetch_delegation_result to keep waiting, "
                    "or use an explicit cancellation path if cancellation is actually intended."
                )

            if not wait_timeout_wake_registered and wait_timeout_auto_wake_reason:
                fallback_payload["wait_timeout_auto_wake"] = {
                    "registered": False,
                    "reason": wait_timeout_auto_wake_reason,
                }
                if wait_timeout_auto_wake_reason == "nested_parent_worker":
                    fallback_payload["message"] = (
                        f"{fallback_payload['message']} Auto-wake was not registered because this "
                        "conversation is itself a delegated worker: collect this ticket with "
                        "fetch_delegation_result before finishing your own answer."
                    )

            # Applied last so a promoted ticket never carries fetch guidance
            # (including the abort_on_timeout message above).
            fallback_payload = project_wait_timeout_auto_wake_notice(fallback_payload)
            return _project_direct_result(fallback_payload)

        payload = build_state_payload(
            state=state,
            include_process_trace=include_process_trace,
            include_output_text=include_output_text,
        )
        should_resolve_completed_result = (
            str(state.status) == str(ExecutionStatus.COMPLETED)
            and not _has_projection_value(payload.get("final_output"))
        )
        if should_resolve_completed_result:
            worker_fact_result = await load_parent_worker_fact_result_for_user(
                ticket_id=execution_id,
                user_id=user_id,
                state=state,
            )
            _merge_worker_fact_result_into_payload(payload=payload, worker_fact_result=worker_fact_result)
        if should_resolve_completed_result and not _has_projection_value(payload.get("final_output")):
            execution_result_projection = await load_execution_result_projection_for_user(
                ticket_id=execution_id,
                user_id=user_id,
                state=state,
            )
            _merge_worker_fact_result_into_payload(payload=payload, worker_fact_result=execution_result_projection, verified_execution_projection=True)
        _attach_worker_machine_verdict(
            payload,
            expected=worker_lifecycle.result_contract == "machine_verdict",
        )
        output_text_for_detection = extract_output_text(payload.get("final_output"))
        if not isinstance(output_text_for_detection, str) or not output_text_for_detection.strip():
            raw_ot = payload.get("output_text")
            output_text_for_detection = raw_ot if isinstance(raw_ot, str) else None

        observability_payload, worker_errors = build_observability_bundle(
            state=state,
            wait_completed=completed,
            wait_if_processing=False,
            cancel_requested=False,
            include_trace_segments=False,
            include_thinking_trace=False,
            include_trace_details=False,
            include_low_signal=False,
            include_orchestration_dashboard=False,
            include_progress_details=False,
            trace_cursor=0,
            trace_limit=DEFAULT_TRACE_LIMIT,
            live_trace_segments=[],
        )
        incomplete_reason = detect_incomplete_reason(state=state, output_text=output_text_for_detection)
        if (
            incomplete_reason is None
            and worker_errors
            and str(state.status) == str(ExecutionStatus.COMPLETED)
            and looks_like_failure_output_text(output_text_for_detection)
        ):
            incomplete_reason = "worker_errors_detected"
        if incomplete_reason:
            payload["incomplete"] = True
            payload["incomplete_reason"] = incomplete_reason

        auto_continue_requested_but_disabled = coerce_bool(
            params.get(_LEGACY_AUTO_CONTINUE_REQUESTED_PARAM),
            default=False,
        )
        if auto_continue_requested_but_disabled and incomplete_reason and is_terminal_status(state.status):
            _attach_auto_continue_disabled_notice(
                payload=payload,
                incomplete_reason=incomplete_reason,
            )

        prune_redundant_output_text(payload=payload, include_output_text=include_output_text)
        sync_meta: dict[str, Any] = {
            "execution_mode": "sync",
            "target_ai_id": str(target_ai_id),
            "session_id": str(resolved_session_id),
            "resolved_session_mode": resolved_session_mode,
        }
        if not completed:
            sync_meta["wait_completed"] = False
        payload.update(sync_meta)

        if response_mode == _DEBUG_RESPONSE_MODE:
            debug_payload = dict(observability_payload)
            debug_payload.update(extract_debug_payload(payload=payload))
            prune_redundant_debug_output_text(
                debug_payload=debug_payload,
                final_output=payload.get("final_output"),
                include_output_text=include_output_text,
            )
            if debug_payload:
                payload["debug"] = debug_payload
        else:
            extract_debug_payload(payload=payload)

        try:
            tracking_marker = await mark_delegation_result_seen_for_user(
                db=original_db,
                ticket_id=execution_id,
                user_id=user_id,
                terminal=is_terminal_status(state.status),
                commit=True,
            )
            if tracking_marker:
                payload["delegation_tracking"] = tracking_marker
        except Exception as tracking_exc:
            logger.debug("[AgentDelegate] sync delegation seen marker skipped: %s", tracking_exc)

        payload["summary"] = build_delegation_summary(payload=payload)
        payload["request_id"] = request_id
        if skipped_attachments:
            payload["skipped_attachments"] = skipped_attachments
        return _project_direct_result(payload)

    except HITLInterrupt:
        # The late ``ask`` approval above is a control-flow signal for the
        # Tool Gate checkpoint owner, never a delegation failure.
        raise
    except PermissionError as exc:
        # 공유 AsyncSession에서 rollback은 ORM 인스턴스를 expire시켜
        # 후속 재귀/퍼시스턴스 경로에서 MissingGreenlet을 유발할 수 있다.
        # permission_denied는 비즈니스 검증 실패로 간주하고 rollback 없이 반환한다.
        return _delegate_error(str(exc), "permission_denied")
    except ValueError as exc:
        # invalid_request는 입력/모드 검증 실패이므로 rollback을 강제하지 않는다.
        # 불필요한 rollback은 상위 런타임이 보유한 ORM 상태를 expire시켜
        # 예상치 못한 lazy-load(MissingGreenlet)를 유발한다.
        return _delegate_error(str(exc), "invalid_request")
    except Exception as exc:
        if db is not None:
            await safe_db_rollback(db, context="delegate_task.unhandled")
        if is_db_transaction_state_conflict(exc):
            logger.warning("[AgentDelegate] delegate_task failed with isolated DB transaction-state conflict: %s", exc)
        else:
            logger.error("[AgentDelegate] delegate_task failed: %s", exc, exc_info=True)
        try:
            recovered_payload = await _recover_completed_worker_payload_after_observer_failure(
                ticket_id=parse_uuid_optional(ticket_id_for_error),
                user_id=user_id,
                error_code="delegate_failed",
                error_message=str(exc),
            )
            if recovered_payload is not None:
                return _project_direct_result(recovered_payload)
        except Exception as recovery_exc:
            logger.warning("[AgentDelegate] delegate_task observer failure recovery skipped: %s", recovery_exc)
        return _delegate_error(str(exc), "delegate_failed")


_AWAITING_APPROVAL_CANCEL_NOTE = (
    "Not stopped: this ticket is parked for a person's approval and may run again once approved. "
    "An AI cannot withdraw it; ask the Owner to decline the pending approval if this work must not run."
)


def _attach_awaiting_approval_cancel_note(payload: dict[str, Any]) -> dict[str, Any]:
    """request_cancel_if_processing on a HITL-parked ticket: fetched, not stopped."""

    payload["awaiting_approval"] = True
    payload["cancel_requested"] = False
    existing = str(payload.get("message") or "").strip()
    payload["message"] = (
        f"{existing} {_AWAITING_APPROVAL_CANCEL_NOTE}" if existing else _AWAITING_APPROVAL_CANCEL_NOTE
    )
    return payload


async def fetch_delegation_result(
    params: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    params = dict(params or {})
    context = context or {}
    request_id = str(uuid4())

    def _fetch_error(message: str, error_code: str, *, response_ticket_id: str | None = None) -> dict[str, Any]:
        return _error(message, error_code, request_id=request_id, ticket_id=response_ticket_id)

    db = context.get("db")
    if db is None:
        return _fetch_error("데이터베이스 세션이 필요합니다.", "missing_db")

    user_id = parse_uuid_optional(context.get("user_id"))
    if user_id is None:
        return _fetch_error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")

    ticket_id = parse_uuid_optional(params.get("ticket_id"))
    if ticket_id is None:
        return _fetch_error("ticket_id는 유효한 UUID여야 합니다.", "invalid_ticket_id")

    ai_network_config = await load_ai_network_config(context)
    # Shown to the person on ``ask``: the request as made, before projection.
    approval_skeleton_args = dict(params)
    policy_error = _enforce_ai_network_action_policy(
        config=ai_network_config,
        action="fetch_delegation_result",
        params=params,
        context=context,
        approve=False,
    )
    if policy_error is not None:
        return _fetch_error(*policy_error, response_ticket_id=str(ticket_id))
    policy_error = _apply_ai_network_fetch_policy_to_params(params=params, config=ai_network_config)
    if policy_error is not None:
        return _fetch_error(*policy_error, response_ticket_id=str(ticket_id))
    fetch_config = getattr(ai_network_config, "fetch", None)
    _apply_active_tool_observer_wait_cap(
        params=params,
        context=context,
        timeout_key="wait_timeout_seconds",
        cap_seconds=int(
            getattr(
                fetch_config,
                "active_tool_fetch_wait_cap_seconds",
                DEFAULT_ACTIVE_TOOL_FETCH_WAIT_CAP_SECONDS,
            )
        ),
        wait_mode_enabled=coerce_bool(params.get("wait_if_processing"), default=False),
    )

    mark_seen = coerce_bool(params.get("mark_seen"), default=True)
    consumption_claim: dict[str, Any] | None = None
    # Set when request_cancel_if_processing reached a ticket parked for a
    # person's HITL decision: the ticket is fetched (it is not "processing"),
    # and the response must not let "status: interrupted" read as "stopped".
    awaiting_approval_cancel_note = False

    def _attach_consumption_claim(payload: dict[str, Any]) -> dict[str, Any]:
        if consumption_claim:
            payload["result_consumption"] = dict(consumption_claim)
        if awaiting_approval_cancel_note:
            _attach_awaiting_approval_cancel_note(payload)
        return payload

    async def _claim_terminal_result_consumption() -> dict[str, Any]:
        try:
            return await claim_delegation_result_consumption_for_user(
                db=db,
                ticket_id=ticket_id,
                user_id=user_id,
                commit=True,
            )
        except DelegationResultConsumptionClaimError:
            raise
        except Exception as exc:
            raise DelegationResultConsumptionClaimError(
                "delegated worker result-consumption storage/arbitration failed"
            ) from exc
    parent_worker_fact_already_delivered = False
    trace_limit, trace_limit_error = _parse_bounded_int(
        params.get("trace_limit"),
        field="trace_limit",
        default=DEFAULT_TRACE_LIMIT,
        minimum=1,
        maximum=MAX_TRACE_LIMIT,
    )
    if trace_limit_error is not None:
        return _fetch_error(trace_limit_error, "invalid_trace_limit", response_ticket_id=str(ticket_id))
    trace_cursor, trace_cursor_error = _parse_bounded_int(
        params.get("trace_cursor"),
        field="trace_cursor",
        default=0,
        minimum=0,
        maximum=MAX_TRACE_CURSOR,
    )
    if trace_cursor_error is not None:
        return _fetch_error(trace_cursor_error, "invalid_trace_cursor", response_ticket_id=str(ticket_id))

    try:
        state = await load_execution_for_user(ticket_id=ticket_id, user_id=user_id)
        if state is None:
            return _fetch_error(
                "해당 ticket_id 실행을 찾을 수 없거나 접근 권한이 없습니다. delegate_task의 반환값 ticket_id를 그대로 사용하세요.",
                "ticket_not_found",
                response_ticket_id=str(ticket_id),
            )

        cancel_caller_ai_id = None
        if coerce_bool(params.get("request_cancel_if_processing"), default=False) and not is_terminal_status(
            state.status
        ):
            # Stopping a ticket is an object-level control action: only the AI
            # that delegated it may stop it, and a legacy ticket without a
            # recorded delegating AI is refused (fail closed, decision D9). An
            # already-ended ticket has nothing to stop: it is simply fetched.
            cancel_caller_ai_id = resolve_delegation_caller_ai_id(context)
            cancel_caller_failure = verify_delegation_ticket_caller(
                extract_delegation_obligation_metadata(getattr(state, "input_data", None)),
                cancel_caller_ai_id,
                require_recorded_caller=True,
            )
            if cancel_caller_failure is not None:
                return _error(
                    "request_cancel_if_processing은 이 ticket을 위임한 AI만 요청할 수 있습니다. "
                    "현재 AI의 verified current_ai_id가 ticket에 기록된 caller_ai_id와 같아야 합니다.",
                    cancel_caller_failure.error_code,
                    request_id=request_id,
                    ticket_id=str(ticket_id),
                    **cancel_caller_failure.details(),
                )
        elif coerce_bool(params.get("request_cancel_if_processing"), default=False) and str(
            state.status
        ) == str(ExecutionStatus.INTERRUPTED):
            # A HITL-parked ticket is not stopped and an AI cannot withdraw it
            # (same live actionability rule as ai_network cancel's
            # ticket_awaiting_approval, decision D8); the legacy flag keeps its
            # "an ended ticket is simply fetched" contract and says so.
            from kait_os_main.services.execution.hitl_runtime_state import execution_awaits_hitl_decision

            awaiting_approval_cancel_note = await execution_awaits_hitl_decision(db, state=state)

        parent_worker_fact_already_delivered = delegation_parent_worker_fact_delivered(
            getattr(state, "input_data", None),
        )
        observed_result_override = str(params.get("observed_result_override") or "").strip().lower()
        if observed_result_override not in {"", "audit_delivery", "recover_missing_context"}:
            return _fetch_error(
                "observed_result_override must be audit_delivery or recover_missing_context.",
                "invalid_observed_result_override",
                response_ticket_id=str(ticket_id),
            )
        # Human approval (``ask``) last: the fetch/cancel switches, the ticket
        # lookup and the cancel caller check have already refused what they
        # refuse, and nothing has been claimed, marked seen or cancelled yet.
        _require_ai_network_action_approval(
            config=ai_network_config,
            action="fetch_delegation_result",
            skeleton_args=approval_skeleton_args,
            context=context,
        )
        if mark_seen and is_terminal_status(state.status):
            consumption_claim = await _claim_terminal_result_consumption()
        if parent_worker_fact_already_delivered and not observed_result_override:
            return _attach_consumption_claim({
                "success": True,
                "ticket_id": str(ticket_id),
                "status": str(state.status),
                "is_terminal": is_terminal_status(state.status),
                "already_delivered_via_worker_fact": True,
                "observation_state": "already_observed",
                "fetch_performed": False,
                "next_action": "use_observed_worker_fact_result",
                "message": "This terminal worker result is already present in the parent context via worker_fact. Use the observed result; do not fetch the same ticket again.",
                "request_id": request_id,
            })
        if parent_worker_fact_already_delivered and observed_result_override == "audit_delivery":
            return _attach_consumption_claim({
                "success": True,
                "ticket_id": str(ticket_id),
                "status": str(state.status),
                "is_terminal": is_terminal_status(state.status),
                "already_delivered_via_worker_fact": True,
                "observation_state": "already_observed",
                "fetch_performed": False,
                "observed_result_override": "audit_delivery",
                "next_action": "use_observed_worker_fact_result",
                "fetch_duplicate_guard": {
                    "triggered": True,
                    "reason": "parent_worker_fact_already_delivered",
                    "message": "This terminal worker result was already delivered to the parent context via worker_fact; the explicit delivery audit must not become a new answer surface.",
                },
                "message": "Worker-fact delivery is already recorded. The audit did not reconstruct or return the terminal body.",
                "request_id": request_id,
            })
        if parent_worker_fact_already_delivered and mark_seen:
            mark_seen = False

        wait_if_processing = coerce_bool(params.get("wait_if_processing", False), default=False)
        request_cancel_if_processing = coerce_bool(params.get("request_cancel_if_processing"), default=False)
        wait_completed = True
        cancel_requested = False
        fetch_obs_context = build_delegate_obs_context(
            {
                "delegate_request_id": request_id,
                "ticket_id": ticket_id,
                "child_execution_id": ticket_id,
                "user_id": user_id,
                "stage": "fetch",
            },
            wait_if_processing=wait_if_processing,
            request_cancel_if_processing=request_cancel_if_processing,
        )

        verbose = coerce_bool(params.get("verbose"), default=False)
        requested_response_mode = params.get("response_mode")
        debug_flags_enabled = verbose or _has_truthy_debug_flag(params=params, keys=_FETCH_DEBUG_FLAG_KEYS)
        response_mode = _resolve_response_mode(
            raw_mode=requested_response_mode,
            debug_flags_enabled=debug_flags_enabled,
        )
        if not response_mode:
            return _fetch_error("response_mode는 compact 또는 debug만 허용됩니다.", "invalid_response_mode", response_ticket_id=str(ticket_id))

        emit_delegate_obs(
            logger,
            "info",
            "delegate.fetch.requested",
            fetch_obs_context,
            response_mode=response_mode,
        )

        include_trace_segments = response_mode == _DEBUG_RESPONSE_MODE and coerce_bool(
            params.get("include_trace_segments"),
            default=verbose,
        )
        include_thinking_trace = response_mode == _DEBUG_RESPONSE_MODE and coerce_bool(
            params.get("include_thinking_trace"),
            default=False,
        )
        trace_include_details = response_mode == _DEBUG_RESPONSE_MODE and coerce_bool(
            params.get("trace_include_details"),
            default=False,
        )
        include_low_signal = response_mode == _DEBUG_RESPONSE_MODE and coerce_bool(
            params.get("include_low_signal"),
            default=verbose,
        )
        include_output_text = response_mode == _DEBUG_RESPONSE_MODE and coerce_bool(
            params.get("include_output_text"),
            default=False,
        )
        include_orchestration_dashboard = response_mode == _DEBUG_RESPONSE_MODE and coerce_bool(
            params.get("include_orchestration_dashboard"),
            default=verbose,
        )
        include_progress_details = response_mode == _DEBUG_RESPONSE_MODE and coerce_bool(
            params.get("include_progress_details"),
            default=verbose,
        )

        live_trace_segments: list[dict[str, Any]] = []
        if wait_if_processing and not is_terminal_status(state.status):
            wait_forever = coerce_bool(params.get("wait_forever"), default=False)
            timeout_seconds = None if wait_forever else coerce_int(
                params.get("wait_timeout_seconds"),
                default=DEFAULT_WAIT_TIMEOUT_SECONDS,
                minimum=1,
                maximum=3600,
            )
            poll_interval_seconds = coerce_float(
                params.get("poll_interval_seconds"),
                default=DEFAULT_POLL_INTERVAL_SECONDS,
                minimum=0.1,
                maximum=10.0,
            )
            emit_delegate_obs(
                logger,
                "info",
                "delegate.fetch.wait_started",
                fetch_obs_context,
                timeout_seconds=timeout_seconds,
                poll_interval_seconds=poll_interval_seconds,
            )
            live_trace_task: asyncio.Task[list[dict[str, Any]]] | None = None
            if include_trace_segments:
                live_trace_task = asyncio.create_task(
                    collect_live_trace_segments(
                        ticket_id=ticket_id,
                        timeout_seconds=timeout_seconds,
                        include_thinking_trace=include_thinking_trace,
                        include_details=trace_include_details,
                        include_low_signal=include_low_signal,
                        max_events=trace_limit,
                        logger=logger,
                    )
                )

            state, wait_completed = await wait_for_execution_state(
                ticket_id=ticket_id,
                user_id=user_id,
                timeout_seconds=timeout_seconds,
                poll_interval_seconds=poll_interval_seconds,
                observability_context=build_delegate_obs_context(fetch_obs_context, stage="fetch", wait_origin="fetch_delegation_result"),
            )
            if state is None:
                return _fetch_error("실행 상태를 찾을 수 없습니다.", "execution_not_found", response_ticket_id=str(ticket_id))
            if live_trace_task:
                if not live_trace_task.done():
                    live_trace_task.cancel()
                with suppress(asyncio.CancelledError):
                    live_trace_segments = await live_trace_task

        state = await recover_state_observability_from_recursion_checkpoints(
            state=state,
            db=db,
            user_id=user_id,
        )
        if mark_seen and consumption_claim is None and is_terminal_status(state.status):
            consumption_claim = await _claim_terminal_result_consumption()
        include_process_trace = extract_include_process_trace_flag(params=params, state=state)
        payload = build_state_payload(
            state=state,
            include_process_trace=include_process_trace,
            include_output_text=include_output_text,
        )
        delegation_metadata = extract_delegation_obligation_metadata(getattr(state, "input_data", None)) or {}
        worker_ai_id = delegation_metadata.get("target_ai_id") or getattr(state, "ai_instance_id", None)
        worker_name = delegation_metadata.get("target_ai_name")
        if worker_ai_id not in (None, ""):
            payload["worker_ai_id"] = str(worker_ai_id)
        if worker_name not in (None, ""):
            payload["worker_name"] = str(worker_name)
        should_resolve_completed_result = (
            str(state.status) == str(ExecutionStatus.COMPLETED)
            and not _has_projection_value(payload.get("final_output"))
        )
        worker_fact_result = None
        execution_result_projection = None
        if should_resolve_completed_result:
            worker_fact_result = await load_parent_worker_fact_result_for_user(
                ticket_id=ticket_id,
                user_id=user_id,
                state=state,
            )
            _merge_worker_fact_result_into_payload(payload=payload, worker_fact_result=worker_fact_result)
        if should_resolve_completed_result and not _has_projection_value(payload.get("final_output")):
            execution_result_projection = await load_execution_result_projection_for_user(
                ticket_id=ticket_id,
                user_id=user_id,
                state=state,
            )
            _merge_worker_fact_result_into_payload(payload=payload, worker_fact_result=execution_result_projection, verified_execution_projection=True)
        if (
            str(state.status) == str(ExecutionStatus.COMPLETED)
            and _has_projection_value(payload.get("final_output"))
            and execution_result_projection is None
            and callable(getattr(db, "execute", None))
        ):
            # A stored final body is authoritative, but does not contain the
            # server-derived links to closed pre-steering answer revisions.
            # Read those links with the same user/ticket scope, without merging
            # an older canonical body or rebuilding the already-observed no-op.
            try:
                # The metadata read uses its own session: failure must not poison
                # the shared session or discard the already-authorized body.
                revision_projection = await load_execution_result_projection_for_user(
                    ticket_id=ticket_id,
                    user_id=user_id,
                    state=state,
                )
            except Exception as revision_exc:
                revision_projection = None
                payload["prior_result_revisions_unavailable"] = True
                payload.setdefault("warnings", []).append(
                    "Prior-result revision links could not be checked; do not assume there are no earlier findings."
                )
                logger.warning(
                    "[AgentDelegate] revision metadata unavailable ticket=%s error_type=%s",
                    ticket_id, type(revision_exc).__name__,
                )
            if isinstance(revision_projection, dict):
                _merge_worker_fact_result_into_payload(
                    payload=payload,
                    worker_fact_result={
                        key: revision_projection[key]
                        for key in ("prior_result_revisions", "prior_result_revisions_window_truncated")
                        if key in revision_projection
                    },
                )
        _attach_worker_machine_verdict(
            payload,
            expected=_worker_machine_verdict_expected(getattr(state, "input_data", None)),
        )
        output_text_for_detection = extract_output_text(payload.get("final_output"))
        if not isinstance(output_text_for_detection, str) or not output_text_for_detection.strip():
            raw_ot = payload.get("output_text")
            output_text_for_detection = raw_ot if isinstance(raw_ot, str) else None
        prune_redundant_output_text(payload=payload, include_output_text=include_output_text)
        result_source = "none"
        if _has_projection_value(payload.get("final_output")):
            if should_resolve_completed_result and isinstance(execution_result_projection, dict) and payload.get("final_output") == execution_result_projection.get("final_output"):
                result_source = "execution_projection"
            elif should_resolve_completed_result and isinstance(worker_fact_result, dict) and payload.get("final_output") == worker_fact_result.get("final_output"):
                result_source = "parent_worker_fact"
            else:
                result_source = "state_final_output"
        elif isinstance(payload.get("output_text"), str) and bool(payload.get("output_text", "").strip()):
            result_source = "state_output_text_only"
        if result_source != "none":
            payload["result_source"] = result_source
        if parent_worker_fact_already_delivered:
            payload["already_delivered_via_worker_fact"] = True
            payload["observation_state"] = "already_observed"
            payload["fetch_performed"] = True
            payload["observed_result_override"] = observed_result_override
            if observed_result_override == "audit_delivery":
                payload["fetch_duplicate_guard"] = {
                    "triggered": True,
                    "reason": "parent_worker_fact_already_delivered",
                    "message": "This terminal worker result was already delivered to the parent context via worker_fact; the explicit delivery audit must not become a new answer surface.",
                }
            elif observed_result_override == "recover_missing_context":
                payload["observation_recovery"] = {
                    "performed": True,
                    "reason": "caller_declared_terminal_body_missing_from_current_context",
                    "message": "Recovered a previously delivered terminal result because the caller explicitly declared that the worker_fact body is missing from current context.",
                }
        emit_delegate_obs(
            logger,
            "info",
            "delegate.fetch.result_source_selected",
            fetch_obs_context,
            result_source=result_source,
            final_output_present=_has_projection_value(payload.get("final_output")),
            output_text_present=isinstance(payload.get("output_text"), str) and bool(payload.get("output_text", "").strip()),
            parent_worker_fact_found=isinstance(worker_fact_result, dict),
            execution_projection_found=isinstance(execution_result_projection, dict),
        )

        if request_cancel_if_processing and not is_terminal_status(state.status) and cancel_caller_ai_id is not None:
            # Cooperative stop through the shared cancel owner: a running worker
            # keeps its row (status stays running) until it has saved its partial
            # output and committed INTERRUPTED itself.
            cancel_outcome = await request_delegation_ticket_cancel(
                ticket_id=ticket_id,
                user_id=user_id,
                caller_ai_id=cancel_caller_ai_id,
                surface="fetch_delegation_result",
                parent_execution_id=str(context.get("execution_id") or "").strip() or None,
                tool_call_id=str(context.get("tool_call_id") or "").strip() or None,
            )
            cancel_requested = cancel_outcome.accepted
            payload["cancel_requested"] = cancel_outcome.accepted
            payload["cancel_interrupt_signalled"] = bool(
                cancel_outcome.status_after == str(ExecutionStatus.RUNNING)
                and cancel_outcome.accepted
                and not cancel_outcome.notification_failed
            )
            if cancel_outcome.status_after:
                payload["status"] = cancel_outcome.status_after
                payload["is_terminal"] = cancel_outcome.is_terminal

            if cancel_outcome.accepted and cancel_outcome.is_terminal:
                refreshed_state = await load_execution_for_user(ticket_id=ticket_id, user_id=user_id)
                if refreshed_state is not None:
                    state = refreshed_state
                    payload["is_terminal"] = is_terminal_status(refreshed_state.status)
                    payload["status"] = str(refreshed_state.status)

        observability_payload, worker_errors = build_observability_bundle(
            state=state,
            wait_completed=wait_completed,
            wait_if_processing=wait_if_processing,
            cancel_requested=cancel_requested,
            include_trace_segments=include_trace_segments,
            include_thinking_trace=include_thinking_trace,
            include_trace_details=trace_include_details,
            include_low_signal=include_low_signal,
            include_orchestration_dashboard=include_orchestration_dashboard,
            include_progress_details=include_progress_details,
            trace_cursor=trace_cursor,
            trace_limit=trace_limit,
            live_trace_segments=live_trace_segments,
        )
        if not wait_completed:
            _attach_wait_timeout_observation(
                payload=payload,
                state=state,
                timeout_seconds=timeout_seconds if wait_if_processing else None,
            )
            payload["wait_completed"] = False
        elif not is_terminal_status(state.status):
            # Plain fetch of a still-running worker: one compact line (step/node/elapsed).
            # Top-level "progress" dict is a debug-only key, so compact mode gets a string.
            running_progress_line = format_delegated_worker_progress_line(
                build_delegated_worker_progress_from_state(state)
            )
            if running_progress_line:
                payload["progress_summary"] = running_progress_line

        incomplete_reason = detect_incomplete_reason(state=state, output_text=output_text_for_detection)
        if (
            incomplete_reason is None
            and worker_errors
            and str(state.status) == str(ExecutionStatus.COMPLETED)
            and looks_like_failure_output_text(output_text_for_detection)
        ):
            incomplete_reason = "worker_errors_detected"
        if incomplete_reason:
            payload["incomplete"] = True
            payload["incomplete_reason"] = incomplete_reason

        current_status = str(payload.get("status") or state.status)
        payload["status"] = current_status
        payload["is_terminal"] = is_terminal_status(current_status)
        # payload["success"]는 build_state_payload에서 결정된 값을 유지한다.
        # (터미널 상태에 도달했다면 작업의 성공 여부와 관계없이 '상태 조회' 도구 자체는 성공한 것으로 간주)

        if consumption_claim:
            payload["result_consumption"] = dict(consumption_claim)
        elif mark_seen:
            try:
                tracking_marker = await mark_delegation_result_seen_for_user(
                    db=db,
                    ticket_id=ticket_id,
                    user_id=user_id,
                    terminal=False,
                    commit=True,
                )
                if tracking_marker:
                    payload["delegation_tracking"] = tracking_marker
            except Exception as tracking_exc:
                logger.debug("[AgentDelegate] delegation checked marker skipped: %s", tracking_exc)

        auto_continue_requested_but_disabled = coerce_bool(
            params.get(_LEGACY_AUTO_CONTINUE_REQUESTED_PARAM),
            default=False,
        )
        if auto_continue_requested_but_disabled and incomplete_reason and is_terminal_status(state.status):
            _attach_auto_continue_disabled_notice(
                payload=payload,
                incomplete_reason=incomplete_reason,
            )

        if wait_if_processing and not wait_completed:
            emit_delegate_obs(
                logger,
                "warning",
                "delegate.fetch.wait_timeout",
                fetch_obs_context,
                status_after=str(payload.get("status") or state.status),
                outcome="wait_timeout",
            )
            payload["message"] = (
                "Worker is still running; the wait window ended, not the task. "
                "Call fetch_delegation_result again to keep waiting — this is the expected path. "
                "Do not call delegate_task for this task again: that starts a new worker session and duplicates work already owned. "
                "Before ending your turn, check auto_wake_expected for this ticket in open_tickets: when it is false "
                "no worker_fact wake is registered, so only fetch_delegation_result will ever return this result and "
                "the ticket stays an unclosed obligation until you do."
            )
        elif cancel_requested:
            payload["message"] = "취소 요청이 접수되었습니다. 후속 조회로 최종 상태를 확인하세요."
        if awaiting_approval_cancel_note:
            _attach_awaiting_approval_cancel_note(payload)

        if response_mode == _DEBUG_RESPONSE_MODE:
            debug_payload = dict(observability_payload)
            debug_payload.update(extract_debug_payload(payload=payload))
            prune_redundant_debug_output_text(
                debug_payload=debug_payload,
                final_output=payload.get("final_output"),
                include_output_text=include_output_text,
            )
            if debug_payload:
                payload["debug"] = debug_payload
        else:
            extract_debug_payload(payload=payload)

        payload["request_id"] = request_id
        payload["summary"] = build_delegation_summary(payload=payload)
        return payload

    except HITLInterrupt:
        raise

    except DelegationResultConsumptionClaimError as exc:
        await safe_db_rollback(db, context="fetch_delegation_result.consumption_claim")
        logger.error(
            "[AgentDelegate] fetch_delegation_result consumption claim failed closed: %s",
            exc,
            exc_info=True,
        )
        return _fetch_error(
            "The terminal worker result could not be consumed safely. Retry fetch_result; automatic delivery suppression was not confirmed.",
            "result_consumption_claim_failed",
            response_ticket_id=str(ticket_id),
        )

    except Exception as exc:
        logger.error("[AgentDelegate] fetch_delegation_result failed: %s", exc, exc_info=True)
        try:
            recovered_payload = await _recover_completed_worker_payload_after_observer_failure(
                ticket_id=ticket_id,
                user_id=user_id,
                error_code="fetch_failed",
                error_message=str(exc),
            )
            if recovered_payload is not None:
                recovered_payload["request_id"] = request_id
                return _attach_consumption_claim(recovered_payload)
        except Exception as recovery_exc:
            logger.warning("[AgentDelegate] fetch_delegation_result observer failure recovery skipped: %s", recovery_exc)
        return _fetch_error(str(exc), "fetch_failed", response_ticket_id=str(ticket_id) if ticket_id is not None else None)
