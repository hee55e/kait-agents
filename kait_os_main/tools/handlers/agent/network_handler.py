from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable
from uuid import UUID, uuid4

from kait_os_main.core.common.message_actor import (
    DIRECT_ACTOR_STEER_INTENTS,
    normalize_direct_actor_steer_intent,
)

from kait_os_main.core.execution.delegation_obligation import (
    DELEGATION_OBLIGATION_DEFAULT_DISPLAY_LIMIT,
    DELEGATION_OBLIGATION_MAX_DISPLAY_LIMIT,
    extract_delegation_obligation_metadata,
    list_delegated_worker_activity_for_session,
    list_unchecked_delegated_workers_for_session,
)
from kait_os_main.core.permissions.approval_policy import HITLInterrupt
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.crud.execution import crud_execution_state
from kait_os_main.db_models.database import AsyncSessionLocal
from kait_os_main.services.system.config_provider import (
    AI_NETWORK_PARSED_ATTACHMENT_CHARS_DEFAULT,
    load_ai_network_config,
    resolve_ai_network_attachment_mode,
)

from kait_os_main.db_models.execution_state import ExecutionStatus
from kait_os_main.services.execution.delegation_admission import (
    plan_delegation_batch_admission,
    plan_queued_follow_up_admission,
)
from kait_os_main.services.execution.runtime_wake_dispatch import dispatch_existing_execution_input_wake
from kait_os_main.services.execution.delegation_evidence_cohort import (
    EvidenceCohortReceipt,
    collect_manual_collection_batch,
    load_manual_collection_batch,
    mark_manual_collection_batch_launch_failed,
    project_manual_collection_batch_status,
    reconcile_stale_manual_collection_batch_launches,
    register_manual_collection_batch,
    schedule_manual_collection_batch_ready_continuation,
)

from kait_os_main.tools.handlers.common.hitl_preapproval import is_hitl_preapproved

from .delegation import delegate_task, fetch_delegation_result
from .delegation.constants import (
    AI_NETWORK_PARENT_DISPOSITION_CONTEXT_KEY,
    STEER_ATTACHMENTS_UNSUPPORTED_ERROR_CODE,
)
from .delegation.runtime import (
    DELEGATION_CALLER_MISSING_PROVENANCE_CODE,
    DELEGATION_CALLER_UNRECORDED_CODE,
    WORKER_SESSION_STOPPED_BY_OWNER_CODE,
    find_worker_session_restart_block,
    request_delegation_ticket_cancel,
    resolve_delegation_caller_ai_id,
    verify_delegation_ticket_caller,
)
from .network_policy import (
    AI_NETWORK_POLICY_KEY_BY_ACTION,
    ai_network_async_launch_denial,
    ai_network_attachment_count_denial,
    ai_network_attachment_transport_caps,
    ai_network_cancel_denial,
    ai_network_master_switch_denial,
    ai_network_policy_denial,
    ai_network_target_category_denial,
    ai_network_target_category_prefixes,
    require_ai_network_approval,
)
from .scan_handler import scan_intelligence_network
from .uuid_utils import parse_uuid_optional
from .network_projection import project_notify_delegate_ack as _project_notify_delegate_ack

_logger = logging.getLogger(__name__)

_AI_NETWORK_ACTIONS = frozenset({"lookup", "delegate", "delegate_batch", "collect_batch", "continue_ticket", "fetch_result", "open_tickets", "list_tickets", "list_queue", "cancel"})
_AI_NETWORK_OPTION_KEYS_BY_ACTION: dict[str, frozenset[str]] = {
    "lookup": frozenset(),
    "delegate": frozenset({"wait"}),
    "delegate_batch": frozenset(),
    "collect_batch": frozenset({"wait"}),
    "continue_ticket": frozenset({"wait"}),
    "fetch_result": frozenset({"wait"}),
    "open_tickets": frozenset(),
    "list_tickets": frozenset(),
    "list_queue": frozenset(),
    "cancel": frozenset(),
}
_AI_NETWORK_WAIT_OPTION_KEYS = frozenset({"mode", "timeout_seconds"})
_AI_NETWORK_WAIT_MODES = frozenset({"timeout", "until_complete"})
_AI_NETWORK_PARENT_DISPOSITIONS = frozenset({"continue_independent", "yield_until_result"})

_AI_NETWORK_STEER_INTENTS = DIRECT_ACTOR_STEER_INTENTS
_AI_NETWORK_ACTION_ALLOWED_KEYS: dict[str, frozenset[str]] = {
    "lookup": frozenset({"action", "target_ai_ids", "query", "cursor", "max_results"}),
    "delegate": frozenset({"action", "target_ai_id", "instruction", "attachments", "attachment_mode", "result_policy", "parent_disposition", "options", "evidence_cohort"}),
    "delegate_batch": frozenset({"action", "items", "attachment_mode", "result_policy"}),
    "collect_batch": frozenset({"action", "batch_id", "options"}),
    "continue_ticket": frozenset({"action", "ticket_id", "latest_active", "target_ai_id", "instruction", "attachments", "attachment_mode", "result_policy", "options", "route", "steer_intent"}),
    "fetch_result": frozenset({"action", "ticket_id", "options", "observed_result_override"}),
    "open_tickets": frozenset({"action", "limit"}),
    "list_tickets": frozenset({"action", "limit"}),
    "list_queue": frozenset({"action", "ticket_id", "limit"}),
    "cancel": frozenset({"action", "ticket_id", "reason"}),
}
_AI_NETWORK_INVALID_ACTION_MESSAGE = (
    "action은 lookup/delegate/delegate_batch/collect_batch/continue_ticket/fetch_result/"
    "open_tickets/list_tickets/list_queue/cancel 중 하나여야 합니다."
)
_AI_NETWORK_CANCEL_REASON_MAX_CHARS = 500
_LOOKUP_SOCIAL_DESCRIPTION_MAX_CHARS = 360

_AI_NETWORK_INTERNAL_TRANSPORT_FIELDS = frozenset({"trace_id", "mark_seen"})
# Structured error-object fields besides code/message (ai_network.json outputs.error).
_AI_NETWORK_ERROR_OBJECT_FIELDS = ("hint", "type", "retryable", "retry_after_ms")
_AI_NETWORK_ERROR_DETAIL_FIELDS = frozenset(
    {
        "caller_actor_status",
        "failure_stage",
        "required_context_keys",
        "supported_actions",
        "unsupported_args",
    }
)


def _delegation_queue_owner():
    """Return the delegation queue owner module (lazy import avoids a handler/service cycle)."""

    from kait_os_main.services.execution import delegation_queue

    return delegation_queue


async def enqueue_delegation_queue_item(**kwargs: Any):
    return await _delegation_queue_owner().enqueue_delegation_queue_item(**kwargs)


async def dispatch_next_delegation_queue_item_if_idle(**kwargs: Any):
    return await _delegation_queue_owner().dispatch_next_delegation_queue_item_if_idle(**kwargs)


async def list_delegation_queue_items_for_parent_session(**kwargs: Any):
    return await _delegation_queue_owner().list_delegation_queue_items_for_parent_session(**kwargs)


async def list_delegation_queue_items_for_worker_session(**kwargs: Any):
    return await _delegation_queue_owner().list_delegation_queue_items_for_worker_session(**kwargs)


def _error(message: str, error_code: str, **extra: Any) -> dict[str, Any]:
    error: dict[str, Any] = {
        "code": error_code,
        "message": message,
    }
    for key in _AI_NETWORK_ERROR_OBJECT_FIELDS:
        if key in extra:
            error[key] = extra.pop(key)
    if extra:
        error["details"] = dict(extra)
    return {
        "success": False,
        "error": error,
    }


def normalize_ai_network_action(value: Any) -> str | None:
    action = str(value or "").strip().lower()
    if not action:
        return None
    return action if action in _AI_NETWORK_ACTIONS else None


def _normalize_facade_options(
    *,
    action: str,
    params: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    resolved = dict(params)
    raw_options = resolved.pop("options", None)
    if raw_options is None:
        return resolved, None
    if not isinstance(raw_options, dict):
        return resolved, _error("options는 객체여야 합니다.", "invalid_options")

    flat_wait_options: dict[str, Any] = {}
    flat_wait_option_paths: dict[str, str] = {}
    if action in {"delegate", "continue_ticket", "fetch_result", "collect_batch"}:
        for key in sorted(_AI_NETWORK_WAIT_OPTION_KEYS):
            if key in raw_options:
                flat_wait_options[key] = raw_options.pop(key)
                flat_wait_option_paths[key] = f"options.{key}"

    allowed_options = _AI_NETWORK_OPTION_KEYS_BY_ACTION.get(action, frozenset())
    unknown_options = sorted(str(key) for key in raw_options if str(key) not in allowed_options)
    if unknown_options:
        return resolved, _error(
            "options에 지원하지 않는 필드가 있습니다.",
            "unsupported_options",
            unsupported_args=[f"options.{key}" for key in unknown_options],
        )

    raw_wait_provided = "wait" in raw_options
    raw_wait = raw_options.get("wait")
    wait_arg_paths = (["options.wait"] if raw_wait_provided else []) + sorted(
        flat_wait_option_paths.get(key, f"options.{key}") for key in flat_wait_options
    )
    if action in {"delegate", "continue_ticket"} and wait_arg_paths:
        raw_policy_present = "result_policy" in resolved
        policy = str(resolved.get("result_policy") or "notify").strip().lower()
        if raw_wait_provided and raw_wait is False and not flat_wait_options and policy != "wait":
            raw_wait = None
            raw_wait_provided = False
            wait_arg_paths = []
        elif policy == "notify" and raw_policy_present:
            # Explicit notify owns terminal output via worker_fact/autowake. Treat
            # options.wait as a caller pacing hint, not as permission to expose
            # the worker final_output on the immediate delegate result.
            raw_wait = None
            raw_wait_provided = False
            flat_wait_options = {}
            wait_arg_paths = []
        elif policy == "background" and raw_policy_present:
            # options.wait is a stronger signal than fire-and-forget: the caller
            # wants a bounded observation/result recovery path. Normalize to the
            # foreground wait contract instead of failing an otherwise safe launch,
            # but keep background's no-wake intent: an explicit
            # await_notification=false opts the ticket out of wait-timeout
            # worker_fact auto-wake promotion.
            resolved["result_policy"] = "wait"
            resolved["await_notification"] = False
        elif policy in {"", "default", "notify", "background"}:
            resolved["result_policy"] = "wait"

    if not raw_wait_provided and flat_wait_options:
        raw_wait = dict(flat_wait_options)
    elif raw_wait_provided:
        if isinstance(raw_wait, bool):
            if raw_wait:
                raw_wait = dict(flat_wait_options)
            else:
                if flat_wait_options:
                    return resolved, _error(
                        "options.wait=false와 wait 세부 옵션은 함께 사용할 수 없습니다.",
                        "invalid_options",
                        unsupported_args=wait_arg_paths,
                    )
                if action in {"delegate", "continue_ticket"}:
                    return resolved, _error(
                        f"{action} result_policy=wait에서는 options.wait=false를 사용할 수 없습니다. 기다리지 않으려면 result_policy=notify/background를 사용하세요.",
                        "invalid_options",
                        unsupported_args=["options.wait"],
                    )
                raw_wait = None
        elif isinstance(raw_wait, dict):
            raw_wait = dict(raw_wait)
            for key, value in flat_wait_options.items():
                existing = raw_wait.get(key)
                if existing not in (None, "") and value not in (None, "") and existing != value:
                    source_path = flat_wait_option_paths.get(key, f"options.{key}")
                    return resolved, _error(
                        f"options.wait.{key}와 {source_path}가 서로 다릅니다. canonical options.wait.{key} 하나만 사용하세요.",
                        "invalid_options",
                        unsupported_args=[source_path],
                    )
                if existing in (None, ""):
                    raw_wait[key] = value
        elif raw_wait is not None:
            return resolved, _error("options.wait은 boolean true 또는 객체여야 합니다.", "invalid_options")

    if raw_wait is not None:
        if action == "lookup":
            return resolved, _error("lookup은 options.wait을 지원하지 않습니다.", "unsupported_options")

        unknown_wait = sorted(str(key) for key in raw_wait if str(key) not in _AI_NETWORK_WAIT_OPTION_KEYS)
        if unknown_wait:
            return resolved, _error(
                f"{action} options.wait에 지원하지 않는 필드가 있습니다.",
                "unsupported_options",
                unsupported_args=[f"options.wait.{key}" for key in unknown_wait],
            )

        mode = str(raw_wait.get("mode") or "timeout").strip().lower()
        if mode not in _AI_NETWORK_WAIT_MODES:
            return resolved, _error(
                "options.wait.mode는 timeout/until_complete 중 하나여야 합니다. 단순 상태 확인은 options.wait을 생략하세요.",
                "invalid_options",
            )

        timeout_seconds = raw_wait.get("timeout_seconds")
        # A caller can naturally mean "wait for terminal state, but no longer than
        # this safety cap". Preserve that intent instead of rejecting the call:
        # until_complete remains unbounded only when timeout_seconds is omitted.
        wait_forever = mode == "until_complete" and timeout_seconds in (None, "")

        if action in {"delegate", "continue_ticket"}:
            resolved["wait_forever"] = wait_forever
            if timeout_seconds not in (None, ""):
                resolved.setdefault("sync_timeout_seconds", timeout_seconds)
        elif action == "fetch_result":
            resolved["wait_if_processing"] = True
            resolved["wait_forever"] = wait_forever
            if timeout_seconds not in (None, ""):
                resolved.setdefault("wait_timeout_seconds", timeout_seconds)
        elif action == "collect_batch":
            resolved["wait_for_terminal"] = True
            resolved["wait_forever"] = wait_forever
            if timeout_seconds not in (None, ""):
                resolved.setdefault("wait_timeout_seconds", timeout_seconds)

    return resolved, None


def _normalize_lookup_target_ids(params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    resolved = dict(params)
    if resolved.get("target_ai_ids") not in (None, ""):
        raw_target_ids = resolved.get("target_ai_ids")
        if not isinstance(raw_target_ids, list) or not raw_target_ids:
            return resolved, _error("target_ai_ids는 하나 이상의 UUID 문자열 배열이어야 합니다.", "invalid_target_ai_ids")
        resolved["mode"] = "target"
    elif str(resolved.get("query") or "").strip():
        resolved["mode"] = "search"
    else:
        resolved["mode"] = "discover"
    return resolved, None


def _normalize_delegate_target(params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    resolved = dict(params)
    if resolved.get("target_ai_id") in (None, ""):
        return resolved, _error("delegate에는 target_ai_id가 필요합니다.", "missing_target_ai_id")
    return resolved, None


_AI_NETWORK_BATCH_MAX_ITEMS = 10
_AI_NETWORK_BATCH_ITEM_KEYS = frozenset(
    {"item_id", "target_ai_id", "instruction", "attachments", "attachment_mode"}
)


def _normalize_batch_items(
    *,
    params: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    raw_items = params.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return [], _error("delegate_batch에는 하나 이상의 items가 필요합니다.", "invalid_batch_items")
    if len(raw_items) > _AI_NETWORK_BATCH_MAX_ITEMS:
        return [], _error(
            f"delegate_batch items는 최대 {_AI_NETWORK_BATCH_MAX_ITEMS}개까지 허용됩니다.",
            "batch_item_limit_exceeded",
        )
    inherited_attachment_mode = str(params.get("attachment_mode") or "").strip().lower() or None
    if inherited_attachment_mode not in {None, "reference_first", "inline"}:
        return [], _error(
            "attachment_mode는 reference_first/inline 중 하나여야 합니다.",
            "invalid_attachment_mode",
        )

    normalized: list[dict[str, Any]] = []
    seen_item_ids: set[str] = set()
    for index, raw_item in enumerate(raw_items):
        if not isinstance(raw_item, dict):
            return [], _error(
                "delegate_batch의 각 item은 객체여야 합니다.",
                "invalid_batch_item",
                item_index=index,
            )
        unsupported = sorted(str(key) for key in raw_item if str(key) not in _AI_NETWORK_BATCH_ITEM_KEYS)
        if unsupported:
            return [], _error(
                "delegate_batch item에 지원하지 않는 필드가 있습니다.",
                "unsupported_batch_item_fields",
                item_index=index,
                unsupported_args=unsupported,
            )
        item_id = str(raw_item.get("item_id") or f"item-{index + 1}").strip()
        if not item_id or len(item_id) > 120:
            return [], _error(
                "delegate_batch item_id는 1~120자의 문자열이어야 합니다.",
                "invalid_batch_item_id",
                item_index=index,
            )
        if item_id in seen_item_ids:
            return [], _error(
                "delegate_batch item_id는 batch 안에서 고유해야 합니다.",
                "duplicate_batch_item_id",
                item_id=item_id,
            )
        seen_item_ids.add(item_id)
        target_ai_id = parse_uuid_optional(raw_item.get("target_ai_id"))
        if target_ai_id is None:
            return [], _error(
                "delegate_batch 각 item에는 유효한 target_ai_id가 필요합니다.",
                "invalid_batch_target_ai_id",
                item_id=item_id,
                item_index=index,
            )
        instruction = str(raw_item.get("instruction") or "")
        if not instruction.strip():
            return [], _error(
                "delegate_batch 각 item에는 instruction이 필요합니다.",
                "missing_batch_instruction",
                item_id=item_id,
                item_index=index,
            )
        raw_attachments = raw_item.get("attachments")
        if raw_attachments is None:
            attachments: list[str] = []
        elif isinstance(raw_attachments, list) and all(isinstance(value, str) for value in raw_attachments):
            attachments = [value for value in raw_attachments if value.strip()]
        else:
            return [], _error(
                "delegate_batch item attachments는 문자열 배열이어야 합니다.",
                "invalid_batch_attachments",
                item_id=item_id,
                item_index=index,
            )
        attachment_mode = str(raw_item.get("attachment_mode") or inherited_attachment_mode or "").strip().lower() or None
        if attachment_mode not in {None, "reference_first", "inline"}:
            return [], _error(
                "delegate_batch item attachment_mode는 reference_first/inline 중 하나여야 합니다.",
                "invalid_attachment_mode",
                item_id=item_id,
                item_index=index,
            )
        normalized.append(
            {
                "item_id": item_id,
                "item_index": index,
                "target_ai_id": target_ai_id,
                "instruction": instruction,
                "attachments": attachments,
                "attachment_mode": attachment_mode,
            }
        )
    return normalized, None


def _batch_launch_error(result: Any) -> dict[str, Any]:
    """Per-item launch error in the facade's structured error shape.

    Same canonicalization rule as a single delegate result
    (``_canonicalize_facade_failure_payload``), so a flat primitive failure keeps
    its hint, retryability, category and details (e.g. a retryable
    ``ai_network_concurrency_exceeded`` in a rare race after the batch's own
    reservation).
    """

    if not isinstance(result, dict):
        return {"code": "delegate_launch_failed", "message": "Delegation launch returned no structured result."}
    payload = dict(result)
    payload["success"] = False
    if not isinstance(payload.get("error"), dict) and payload.get("error") in (None, ""):
        payload["error"] = str(payload.get("message") or "Delegation launch failed.")
    if not isinstance(payload.get("error"), dict) and not payload.get("error_code"):
        payload["error_code"] = "delegate_launch_failed"
    _canonicalize_facade_failure_payload(payload)
    error = dict(payload.get("error") or {})
    error.setdefault("code", "delegate_launch_failed")
    return error


async def _delegate_batch(
    *,
    params: dict[str, Any],
    context: dict[str, Any] | None,
    ai_network_config: Any = None,
) -> dict[str, Any]:
    context = context or {}
    db = context.get("db")
    if db is None:
        return _error("데이터베이스 세션이 필요합니다.", "missing_db")
    user_id = parse_uuid_optional(context.get("user_id"))
    parent_session_id = parse_uuid_optional(context.get("session_id"))
    parent_execution_id = parse_uuid_optional(context.get("execution_id"))
    parent_ai_id = resolve_delegation_caller_ai_id(context)
    if user_id is None:
        return _error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")
    if parent_session_id is None or parent_execution_id is None or parent_ai_id is None:
        return _error(
            "delegate_batch에는 UUID session_id, execution_id, current_ai_id 컨텍스트가 필요합니다.",
            "batch_parent_linkage_required",
        )
    if not str(context.get("tool_call_id") or "").strip():
        return _error(
            "delegate_batch에는 parent tool_call_id linkage가 필요합니다.",
            "batch_parent_tool_linkage_required",
        )

    items, items_error = _normalize_batch_items(params=params)
    if items_error is not None:
        return items_error
    result_policy = str(params.get("result_policy") or "notify").strip().lower()
    if result_policy != "notify":
        return _error(
            "delegate_batch는 result_policy=notify만 지원합니다. 완료 결과는 collect_batch로 한 번에 회수하세요.",
            "invalid_batch_result_policy",
        )
    if ai_network_config is None:
        ai_network_config = await load_ai_network_config(context)
    policy_key = AI_NETWORK_POLICY_KEY_BY_ACTION["delegate_batch"]
    # Deny decisions first (complete mediation), human approval last.
    launch_denial = ai_network_policy_denial(
        ai_network_config,
        policy_key=policy_key,
        denied_subject="delegate_batch worker launches",
        check_subsystem=True,
    ) or ai_network_async_launch_denial(ai_network_config)
    if launch_denial is not None:
        return _error(*launch_denial)
    # The batch-ready continuation only ever asks for collect_batch. Refuse to
    # register a batch whose results could never be collected (an obligation
    # that could never close).
    collection_policy_key = AI_NETWORK_POLICY_KEY_BY_ACTION["collect_batch"]
    collection_denial = ai_network_policy_denial(
        ai_network_config,
        policy_key=collection_policy_key,
        denied_subject="collect_batch, which delegate_batch results require",
        check_subsystem=True,
    )
    if collection_denial is not None:
        message, error_code = collection_denial
        return _error(
            f"{message} delegate_batch was not registered because its results could never be collected.",
            error_code,
            required_action="collect_batch",
            policy_key=collection_policy_key,
        )
    for item in items:
        if item["target_ai_id"] == parent_ai_id:
            # Same verdict as delegate_task's target validation, decided for the
            # whole batch before registration.
            return _error(
                "delegate_batch 항목의 target_ai_id로 현재 실행 중인 ai_instance_id를 사용할 수 없습니다. "
                "다른 AI를 선택하세요.",
                "invalid_target_ai_id",
                item_id=item["item_id"],
                item_index=item["item_index"],
                target_ai_id=str(item["target_ai_id"]),
            )
        owned_target = await crud_cognitive_architecture.get_ai_instance(
            db,
            item["target_ai_id"],
            user_id=user_id,
        )
        if owned_target is None:
            return _error(
                "delegate_batch 대상 AI를 찾을 수 없거나 접근 권한이 없습니다.",
                "batch_target_ai_not_found",
                item_id=item["item_id"],
                item_index=item["item_index"],
                target_ai_id=str(item["target_ai_id"]),
            )
        target_denial = ai_network_target_category_denial(owned_target, ai_network_config)
        if target_denial is not None:
            return _error(
                *target_denial,
                item_id=item["item_id"],
                item_index=item["item_index"],
                target_ai_id=str(item["target_ai_id"]),
            )
    # Delegation admission for the whole batch, still before the approval:
    # depth, per-item cycle, and an early tree-concurrency check for all items
    # (all-or-nothing). Owner: services/execution/delegation_admission.py.
    batch_admission, batch_rejection, rejected_item = await plan_delegation_batch_admission(
        db,
        user_id=user_id,
        caller_ai_id=parent_ai_id,
        context=context,
        config=ai_network_config,
        items=items,
    )
    if batch_rejection is not None:
        rejection_fields = batch_rejection.facade_error_fields()
        if rejected_item is not None:
            rejection_fields.update(
                item_id=rejected_item["item_id"],
                item_index=rejected_item["item_index"],
                target_ai_id=str(rejected_item["target_ai_id"]),
            )
        return _error(batch_rejection.message, batch_rejection.error_code, **rejection_fields)
    require_ai_network_approval(
        ai_network_config,
        context,
        policy_key=policy_key,
        skeleton_args={"action": "delegate_batch", "item_count": len(items)},
        approval_subject="delegate_batch worker launches",
    )

    batch_id = uuid4()
    try:
        if batch_admission is not None:
            # Authoritative count under the tree mutex; the planned slots
            # registered below in the same transaction are the reservation, and
            # the single commit releases the mutex.
            confirm_rejection = await batch_admission.confirm(db)
            if confirm_rejection is not None:
                rollback = getattr(db, "rollback", None)
                if callable(rollback):
                    await rollback()
                return _error(
                    confirm_rejection.message,
                    confirm_rejection.error_code,
                    **confirm_rejection.facade_error_fields(),
                )
        await register_manual_collection_batch(
            db=db,
            batch_id=batch_id,
            user_id=user_id,
            parent_session_id=parent_session_id,
            parent_execution_id=parent_execution_id,
            parent_ai_instance_id=parent_ai_id,
            items=[
                {"item_id": item["item_id"], "worker_ai_id": item["target_ai_id"]}
                for item in items
            ],
        )
        await db.commit()
    except Exception as exc:
        rollback = getattr(db, "rollback", None)
        if callable(rollback):
            await rollback()
        return _error(
            "delegate_batch 계획을 durable하게 등록하지 못했습니다.",
            "batch_registration_failed",
            failure_stage="batch_plan_persistence",
            failure_type=type(exc).__name__,
            failure_message=str(exc) or type(exc).__name__,
        )

    async def _launch(item: dict[str, Any]) -> dict[str, Any]:
        delegate_params: dict[str, Any] = {
            "target_ai_id": str(item["target_ai_id"]),
            "instruction": item["instruction"],
            "execution_mode": "async",
            "track_in_parent_session": True,
            "await_notification": True,
            "evidence_cohort": {
                "cohort_id": str(batch_id),
                "slot_id": item["item_id"],
                "required": True,
            },
        }
        if item["attachments"]:
            delegate_params["attachments"] = list(item["attachments"])
        if item["attachment_mode"] is not None:
            delegate_params["attachment_mode"] = item["attachment_mode"]
        try:
            result = await delegate_task(params=delegate_params, context=dict(context))
        except HITLInterrupt:
            raise
        except Exception as exc:
            return {
                "success": False,
                "error": {
                    "code": "delegate_launch_exception",
                    "message": str(exc) or type(exc).__name__,
                },
            }
        return result if isinstance(result, dict) else {"success": False}

    launch_results = await asyncio.gather(*(_launch(item) for item in items))

    async def _project_launch(
        item: dict[str, Any],
        launch_result: dict[str, Any],
    ) -> dict[str, Any]:
        ticket_id = str(launch_result.get("ticket_id") or "").strip()
        launched = bool(launch_result.get("success") is not False and ticket_id)
        projected: dict[str, Any] = {
            "item_id": item["item_id"],
            "item_index": item["item_index"],
            "target_ai_id": str(item["target_ai_id"]),
            "ticket_id": ticket_id or None,
            "launch_status": "launched" if launched else "launch_failed",
        }
        if launched:
            return projected
        error = _batch_launch_error(launch_result)
        projected["error"] = error
        try:
            async with AsyncSessionLocal() as update_db:
                await mark_manual_collection_batch_launch_failed(
                    db=update_db,
                    batch_id=batch_id,
                    item_id=item["item_id"],
                    error=error,
                )
                await update_db.commit()
        except Exception as exc:
            projected["launch_status"] = "launch_record_pending_reconciliation"
            projected["terminalization_error"] = {
                "code": "batch_launch_failure_record_failed",
                "message": str(exc) or type(exc).__name__,
                "recovery_owner": "collect_batch_stale_launch_reconciliation",
            }
        return projected

    projected_items = await asyncio.gather(
        *(
            _project_launch(
                item,
                launch_result if isinstance(launch_result, dict) else {"success": False},
            )
            for item, launch_result in zip(items, launch_results, strict=True)
        )
    )
    launch_failure_count = sum(
        1 for projected in projected_items if projected.get("launch_status") != "launched"
    )

    launched_count = len(items) - launch_failure_count
    batch_ready_continuation: dict[str, Any] | None = None
    try:
        async with AsyncSessionLocal() as ready_db:
            snapshot = await load_manual_collection_batch(
                db=ready_db,
                batch_id=batch_id,
                user_id=user_id,
            )
            if snapshot is not None and snapshot.get("terminal") is True:
                parent_state = await crud_execution_state.get_execution_state_for_user(
                    ready_db,
                    parent_execution_id,
                    user_id,
                )
                if parent_state is not None:
                    batch_ready_continuation = await schedule_manual_collection_batch_ready_continuation(
                        db=ready_db,
                        parent_state=parent_state,
                        receipt=EvidenceCohortReceipt(
                            cohort_id=batch_id,
                            slot_id="batch-ready",
                            required=True,
                            outstanding_required_count=0,
                            evidence_state=str(snapshot.get("evidence_state") or "ready"),
                            contradiction_state=str(snapshot.get("contradiction_state") or "resolved"),
                            synthesis_status="pending",
                            synthesis_revision=0,
                            synthesis_execution_id=None,
                            claim_acquired=False,
                            completion_owner="manual_collection",
                        ),
                    )
    except Exception as exc:
        batch_ready_continuation = {
            "scheduled": False,
            "reason": "batch_ready_continuation_registration_failed",
            "retryable": True,
            "error_type": type(exc).__name__,
        }

    return {
        "success": True,
        "event_type": "delegation_batch_registered",
        "batch_id": str(batch_id),
        "status": (
            "launched"
            if launch_failure_count == 0
            else ("launch_failed" if launched_count == 0 else "partially_launched")
        ),
        "item_count": len(items),
        "launched_count": launched_count,
        "launch_failed_count": launch_failure_count,
        "items": projected_items,
        "result_policy": "notify",
        "collection": {
            "action": "collect_batch",
            "result_owner": "execution_event_journal.worker_fact",
            "terminal_condition": "all_items_terminal_including_failures",
            "ordered_by": "input_item_index",
            "per_worker_parent_wake": False,
            "batch_ready_parent_wake": True,
            "continuation": "ai_network_batch_ready_parent_continuation",
        },
        **(
            {"batch_ready_continuation": batch_ready_continuation}
            if batch_ready_continuation is not None
            else {}
        ),
    }


async def _load_manual_batch_snapshot_isolated(*, batch_id: UUID, user_id: UUID) -> dict[str, Any] | None:
    async with AsyncSessionLocal() as db:
        await reconcile_stale_manual_collection_batch_launches(
            db=db,
            batch_id=batch_id,
            user_id=user_id,
        )
        await db.commit()
        return await load_manual_collection_batch(db=db, batch_id=batch_id, user_id=user_id)


async def _collect_batch(
    *,
    params: dict[str, Any],
    context: dict[str, Any] | None,
    ai_network_config: Any = None,
) -> dict[str, Any]:
    context = context or {}
    if context.get("db") is None:
        return _error("데이터베이스 세션이 필요합니다.", "missing_db")
    user_id = parse_uuid_optional(context.get("user_id"))
    batch_id = parse_uuid_optional(params.get("batch_id"))
    if user_id is None:
        return _error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")
    if batch_id is None:
        return _error("collect_batch에는 유효한 batch_id가 필요합니다.", "invalid_batch_id")
    if ai_network_config is None:
        ai_network_config = await load_ai_network_config(context)
    # collect_batch returns worker result bodies, so fetch.enabled applies too.
    policy_error = await _enforce_ticket_read_policy(
        context,
        action="collect_batch",
        require_fetch_enabled=True,
        ai_network_config=ai_network_config,
    )
    if policy_error is not None:
        return policy_error

    wait_for_terminal = bool(params.get("wait_for_terminal"))
    fetch_config = getattr(ai_network_config, "fetch", None)
    # Same owner switch as fetch_result (delegation/handler._apply_ai_network_fetch_policy_to_params):
    # an Owner-set fetch.force_wait_forever decides whether a wait may be unbounded.
    forced_wait_forever = getattr(fetch_config, "force_wait_forever", None)
    wait_forever = (
        bool(forced_wait_forever)
        if forced_wait_forever is not None
        else params.get("wait_forever") is True
    )
    timeout_seconds: int | None
    if wait_forever:
        timeout_seconds = None
    else:
        default_timeout = int(getattr(fetch_config, "default_wait_timeout_seconds", 900))
        max_timeout = int(getattr(fetch_config, "max_wait_timeout_seconds", 3600))
        raw_timeout = params.get("wait_timeout_seconds", default_timeout)
        try:
            timeout_seconds = max(1, min(int(raw_timeout), max_timeout))
        except (TypeError, ValueError):
            return _error("options.wait.timeout_seconds는 양의 정수여야 합니다.", "invalid_wait_timeout")

    snapshot = await _load_manual_batch_snapshot_isolated(batch_id=batch_id, user_id=user_id)
    if snapshot is None:
        return _error("batch_id를 찾을 수 없거나 접근 권한이 없습니다.", "batch_not_found")

    waited_seconds = 0.0
    if wait_for_terminal and not snapshot["terminal"]:
        loop = asyncio.get_running_loop()
        started_at = loop.time()
        deadline = None if timeout_seconds is None else started_at + timeout_seconds
        while not snapshot["terminal"]:
            if deadline is not None and loop.time() >= deadline:
                waited_seconds = loop.time() - started_at
                return {
                    "success": True,
                    **project_manual_collection_batch_status(snapshot),
                    "status": "processing",
                    "collected": False,
                    "timed_out": True,
                    "wait_observation": {
                        "waited_seconds": round(waited_seconds, 3),
                        "timeout_seconds": timeout_seconds,
                    },
                }
            await asyncio.sleep(0.5)
            snapshot = await _load_manual_batch_snapshot_isolated(batch_id=batch_id, user_id=user_id)
            if snapshot is None:
                return _error("batch_id를 찾을 수 없거나 접근 권한이 없습니다.", "batch_not_found")
        waited_seconds = loop.time() - started_at

    if not snapshot["terminal"]:
        return {
            "success": True,
            **project_manual_collection_batch_status(snapshot),
            "status": "processing",
            "collected": False,
        }

    async with AsyncSessionLocal() as collect_db:
        collected = await collect_manual_collection_batch(
            db=collect_db,
            batch_id=batch_id,
            user_id=user_id,
        )
        if collected is None:
            return _error("batch_id를 찾을 수 없거나 접근 권한이 없습니다.", "batch_not_found")
        await collect_db.commit()
    payload = {"success": True, **collected}
    if waited_seconds:
        payload["wait_observation"] = {"waited_seconds": round(waited_seconds, 3)}
    return payload


def _is_hitl_preapproved(context: dict[str, Any], tool_name: str) -> bool:
    return is_hitl_preapproved(context, tool_name)


async def _enforce_ticket_read_policy(
    context: dict[str, Any],
    *,
    action: str,
    require_fetch_enabled: bool = False,
    ai_network_config: Any = None,
) -> dict[str, Any] | None:
    """Read-side gate (fetch_delegation_result key) for facade ticket reads.

    ``fetch.enabled`` guards only surfaces that return worker result bodies
    (collect_batch); metadata listings (open_tickets/list_tickets/list_queue)
    stay visible so the unchecked-worker guard can always be satisfied.
    """

    if ai_network_config is None:
        ai_network_config = await load_ai_network_config(context)
    policy_key = AI_NETWORK_POLICY_KEY_BY_ACTION.get(action, "fetch_delegation_result")
    denial = ai_network_policy_denial(
        ai_network_config,
        policy_key=policy_key,
        denied_subject=f"action ai_network(action='{action}')",
        check_subsystem=require_fetch_enabled,
    )
    if denial is not None:
        return _error(*denial)
    require_ai_network_approval(
        ai_network_config,
        context,
        policy_key=policy_key,
        skeleton_args={"action": action},
        approval_subject=f"ai_network(action='{action}')",
    )
    return None


@dataclass(frozen=True)
class _TicketWriteAdmission:
    """Enqueue/steer-time admission receipt for one continue_ticket write."""

    policy_admission: dict[str, Any]
    ai_network_config: Any
    attachment_transport_caps: dict[str, int] | None = None
    effective_attachment_mode: str | None = None


async def _enforce_ticket_write_policy(
    context: dict[str, Any],
    *,
    db: Any,
    user_id: UUID,
    route: str,
    ticket_id: UUID,
    worker_ai_id: UUID,
    instruction: str,
    steer_intent: str | None = None,
    attachments: Any = None,
    requested_attachment_mode: Any = None,
    ai_network_config: Any = None,
) -> tuple[dict[str, Any] | None, _TicketWriteAdmission | None]:
    """Write-side gate for continue_ticket steer/queue (delegate_task key).

    route=immediate is gated by delegate_task itself. Queue admission is final:
    the launch later runs outside this use-site projection, so everything the
    use-site restricts (launch mode, attachment mode, attachment caps) is decided
    or frozen here. Every deny decision runs before the ``ask`` approval.
    """

    if ai_network_config is None:
        ai_network_config = await load_ai_network_config(context)
    policy_key = AI_NETWORK_POLICY_KEY_BY_ACTION["continue_ticket"]
    subject = f"ai_network(action='continue_ticket', route='{route}')"
    denial = ai_network_policy_denial(
        ai_network_config,
        policy_key=policy_key,
        denied_subject=f"action {subject}",
        check_subsystem=True,
    )
    if denial is not None:
        return _error(*denial, ticket_id=str(ticket_id), route=route), None

    attachment_transport_caps: dict[str, int] | None = None
    effective_attachment_mode: str | None = None
    if route == "queue":
        mode_denial = ai_network_async_launch_denial(ai_network_config)
        if mode_denial is not None:
            return _error(*mode_denial, ticket_id=str(ticket_id), route=route), None
        effective_attachment_mode, attachment_mode_error = resolve_ai_network_attachment_mode(
            ai_network_config,
            requested_attachment_mode,
        )
        if attachment_mode_error == "invalid_attachment_mode":
            return (
                _error(
                    "attachment_mode는 reference_first 또는 inline만 허용됩니다.",
                    attachment_mode_error,
                    ticket_id=str(ticket_id),
                ),
                None,
            )
        if attachment_mode_error is not None or effective_attachment_mode is None:
            return (
                _error(
                    f"AI_NETWORK_CONFIG denied delegation attachment_mode '{requested_attachment_mode}'.",
                    attachment_mode_error or "ai_network_attachment_mode_denied",
                    ticket_id=str(ticket_id),
                ),
                None,
            )
        attachment_transport_caps = ai_network_attachment_transport_caps(
            ai_network_config,
            parsed_chars_default=AI_NETWORK_PARSED_ATTACHMENT_CHARS_DEFAULT,
        )
        count_denial = ai_network_attachment_count_denial(attachments, attachment_transport_caps)
        if count_denial is not None:
            message, error_code, detail = count_denial
            return _error(message, error_code, ticket_id=str(ticket_id), route=route, **detail), None

    if ai_network_target_category_prefixes(ai_network_config):
        worker_ai = await crud_cognitive_architecture.get_ai_instance(db, worker_ai_id, user_id=user_id)
        target_denial = ai_network_target_category_denial(worker_ai, ai_network_config)
        if target_denial is not None:
            return (
                _error(*target_denial, ticket_id=str(ticket_id), worker_ai_id=str(worker_ai_id)),
                None,
            )

    skeleton_args: dict[str, Any] = {
        "action": "continue_ticket",
        "route": route,
        "ticket_id": str(ticket_id),
        "instruction": instruction,
    }
    if steer_intent:
        skeleton_args["steer_intent"] = steer_intent
    decision = require_ai_network_approval(
        ai_network_config,
        context,
        policy_key=policy_key,
        skeleton_args=skeleton_args,
        approval_subject=subject,
    )
    return None, _TicketWriteAdmission(
        policy_admission={
            "policy_key": policy_key,
            "decision": decision,
            "checked_at": datetime.now(UTC).isoformat(),
        },
        ai_network_config=ai_network_config,
        attachment_transport_caps=attachment_transport_caps,
        effective_attachment_mode=effective_attachment_mode,
    )


_TICKET_CALLER_MISMATCH_PHRASE_BY_ROUTE = {
    "steer": "steer할 수 없습니다",
    "queue": "queue follow-up을 만들 수 없습니다",
    "immediate": "이어갈 수 없습니다",
}


def _verify_ticket_caller(
    delegation: dict[str, Any],
    context: dict[str, Any],
    *,
    route: str,
    ticket_id: UUID,
) -> tuple[UUID | None, dict[str, Any] | None]:
    """Facade envelope over the shared ticket-caller rule (delegation/runtime.py)."""

    current_caller_ai_id = resolve_delegation_caller_ai_id(context)
    failure = verify_delegation_ticket_caller(delegation, current_caller_ai_id)
    if failure is None:
        return current_caller_ai_id, None
    if failure.error_code == DELEGATION_CALLER_MISSING_PROVENANCE_CODE:
        message = f"route={route}에는 현재 resident AI의 verified current_ai_id provenance가 필요합니다."
    else:
        phrase = _TICKET_CALLER_MISMATCH_PHRASE_BY_ROUTE.get(route, "이어갈 수 없습니다")
        message = f"현재 caller AI가 ticket의 canonical caller_ai_id와 다르므로 {phrase}."
    return None, _error(message, failure.error_code, ticket_id=str(ticket_id), **failure.details())


async def _apply_lookup_social_projection(
    *,
    params: dict[str, Any],
    context: dict[str, Any] | None,
) -> None:
    """Request compact roster ontology without adding public selector knobs.

    `lookup` is the social roster sense for the facade. The scan primitive remains
    the policy SSOT, so this helper only asks for fields still visible under the
    runtime config. Capability fields are requested explicitly only when the scan
    visibility config allows both the field names and the capability-detail
    default; otherwise the facade must not set a flag that makes scan append
    denied fields after validation normalization.
    """

    mode = str(params.get("mode") or "discover").strip().lower()
    if mode == "discover":
        desired_fields = ["ai_instance_id", "name", "category", "tags"]
    else:
        desired_fields = ["ai_instance_id", "name", "description", "purpose", "category", "tags"]

    ai_network_config = await load_ai_network_config(context or {})
    scan_config = getattr(ai_network_config, "scan", None)
    allowed_fields = set(getattr(scan_config, "allowed_fields", []) or [])
    capability_details_enabled = bool(getattr(scan_config, "include_capability_details", True))

    capability_fields = {"category", "tags"}
    fields = [
        field
        for field in desired_fields
        if field in allowed_fields and (field not in capability_fields or capability_details_enabled)
    ]
    if fields:
        params["fields"] = fields
    if "description" in fields:
        params.setdefault("description_max_chars", _LOOKUP_SOCIAL_DESCRIPTION_MAX_CHARS)

    # scan_handler appends both category and tags whenever this flag is true;
    # keep it false unless the facade already proved both are allowed.
    params["include_capability_details"] = all(field in fields for field in ("category", "tags"))


_OPEN_TICKETS_PUBLIC_FIELDS = (
    "ticket_id",
    "worker_ai_id",
    "worker_name",
    "status",
    "execution_status",
    "fetch_required",
    "auto_wake_expected",
    "wait_strategy",
    "created_at",
    "updated_at",
    "result_notification",
    "progress",
)


def _compact_open_delegation_ticket(ticket: dict[str, Any]) -> dict[str, Any]:
    """Project only the fields needed to act on an open delegation obligation."""

    compact: dict[str, Any] = {}
    for field in _OPEN_TICKETS_PUBLIC_FIELDS:
        if field not in ticket:
            continue
        value = ticket.get(field)
        if value in (None, "", [], {}):
            continue
        compact[field] = value
    return compact


async def _open_delegation_tickets(
    params: dict[str, Any],
    context: dict[str, Any] | None,
    *,
    ai_network_config: Any = None,
) -> dict[str, Any]:
    context = context or {}
    db = context.get("db")
    if db is None:
        return _error("데이터베이스 세션이 필요합니다.", "missing_db")
    user_id = parse_uuid_optional(context.get("user_id"))
    if user_id is None:
        return _error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")
    session_id = parse_uuid_optional(context.get("session_id"))
    if session_id is None:
        return _error("open_tickets에는 현재 session_id 컨텍스트가 필요합니다.", "missing_session_id")

    policy_error = await _enforce_ticket_read_policy(
        context,
        action="open_tickets",
        ai_network_config=ai_network_config,
    )
    if policy_error is not None:
        return policy_error

    limit, limit_error = _coerce_list_tickets_limit(
        params.get("limit", DELEGATION_OBLIGATION_DEFAULT_DISPLAY_LIMIT)
    )
    if limit_error is not None:
        return limit_error

    # Fetch one sentinel row beyond the public window so the truncation signal is
    # exact whenever limit is below the repository maximum.
    query_limit = min(limit + 1, DELEGATION_OBLIGATION_MAX_DISPLAY_LIMIT)
    raw_tickets = await list_unchecked_delegated_workers_for_session(
        db=db,
        user_id=user_id,
        session_id=session_id,
        limit=query_limit,
    )
    limit_reached = len(raw_tickets) > limit or (
        limit == DELEGATION_OBLIGATION_MAX_DISPLAY_LIMIT and len(raw_tickets) >= limit
    )
    tickets = [_compact_open_delegation_ticket(ticket) for ticket in raw_tickets[:limit]]
    terminal_unread_count = 0
    processing_count = 0
    auto_wake_processing_count = 0
    manual_recovery_processing_count = 0

    for ticket in tickets:
        status = str(ticket.get("status") or "")
        if status in {"terminal_unread", "failed_unread"}:
            terminal_unread_count += 1
        elif status.startswith("processing"):
            processing_count += 1
            if ticket.get("auto_wake_expected") is True:
                auto_wake_processing_count += 1
            else:
                manual_recovery_processing_count += 1
    progressing_count = sum(
        1
        for ticket in tickets
        if isinstance(ticket.get("progress"), dict) and ticket["progress"].get("current_step")
    )

    return {
        "success": True,
        "mode": "open_tickets",
        "count": len(tickets),
        "obligation_window": {
            "scope": "current_session_open_obligations",
            "ordering": "newest_first",
            "limit": limit,
            "max_limit": DELEGATION_OBLIGATION_MAX_DISPLAY_LIMIT,
            "limit_reached": limit_reached,
        },
        "tickets": tickets,
        "guidance": {
            "terminal_unread": "fetch_result",
            "processing_auto_wake": "wait_for_worker_fact_no_poll",
            "processing_manual": "one_intentional_long_fetch_wait",
            "active_work_owner": "worker",
        },
        "obligation_summary": {
            "terminal_unread": terminal_unread_count,
            "processing": processing_count,
            "auto_wake_processing": auto_wake_processing_count,
            "manual_recovery_processing": manual_recovery_processing_count,
            "progressing": progressing_count,
            # A full display window may hide older unread/processing obligations.
            # Finalization gates must fail closed until the caller widens the window.
            "must_review_before_final_answer": terminal_unread_count > 0 or limit_reached,
            "must_hold_dependent_final_answer": processing_count > 0 or limit_reached,
        },
    }


_LIST_TICKETS_PUBLIC_FIELDS = (
    "ticket_id",
    "worker_ai_id",
    "worker_name",
    "status",
    "execution_status",
    "terminal",
    "unread",
    "delivered_via_worker_fact",
    "fetch_required",
    "auto_wake_expected",
    "wait_strategy",
    "created_at",
    "updated_at",
    "task_summary",
    "result_notification",
    "progress",
)


def _compact_delegation_ticket_activity(ticket: dict[str, Any]) -> dict[str, Any]:
    """Project the worker ledger item without taking ownership of result payloads."""

    compact: dict[str, Any] = {}
    for field in _LIST_TICKETS_PUBLIC_FIELDS:
        if field not in ticket:
            continue
        value = ticket.get(field)
        if value in (None, "") and field not in {"terminal", "unread"}:
            continue
        compact[field] = value
    return compact



_QUEUE_PUBLIC_FIELDS = (
    # Only launched_ticket_id is a public ticket handle accepted by other actions.
    # Queue row/root/predecessor IDs are persistence linkage and have no public owner.
    "launched_ticket_id",
    "position",
    "status",
    "created_at",
    "updated_at",
    "launched_at",
    "completed_at",
)


def _compact_delegation_queue_item(item: dict[str, Any]) -> dict[str, Any]:
    """Project queue state without exposing instruction, attachments, or internal identities."""

    compact = {
        field: item.get(field)
        for field in _QUEUE_PUBLIC_FIELDS
        if field in item and item.get(field) not in (None, "", [], {})
    }
    # Why a follow-up was closed without running (e.g. an explicit stop of the
    # ticket ahead of it). Only the reason code is public.
    error_info = item.get("error_info")
    if item.get("status") == "cancelled" and isinstance(error_info, dict):
        cancel_reason = str(error_info.get("reason") or "").strip()
        if cancel_reason:
            compact["cancel_reason"] = cancel_reason
    return compact



def _compact_delegation_queue_dispatch(dispatch: Any) -> dict[str, Any] | None:
    if not isinstance(dispatch, dict):
        return None
    compact = {
        key: dispatch.get(key)
        for key in ("dispatched", "reason")
        if key in dispatch and dispatch.get(key) not in (None, "")
    }
    queue_item = dispatch.get("queue_item")
    if isinstance(queue_item, dict):
        compact["queue_item"] = _compact_delegation_queue_item(queue_item)
    return compact


def _coerce_list_tickets_limit(raw_limit: Any) -> tuple[int, dict[str, Any] | None]:
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        return DELEGATION_OBLIGATION_DEFAULT_DISPLAY_LIMIT, _error(
            f"limit은 1 이상 {DELEGATION_OBLIGATION_MAX_DISPLAY_LIMIT} 이하의 정수여야 합니다.",
            "invalid_limit",
        )
    if limit < 1 or limit > DELEGATION_OBLIGATION_MAX_DISPLAY_LIMIT:
        return DELEGATION_OBLIGATION_DEFAULT_DISPLAY_LIMIT, _error(
            f"limit은 1 이상 {DELEGATION_OBLIGATION_MAX_DISPLAY_LIMIT} 이하의 정수여야 합니다.",
            "invalid_limit",
        )
    return limit, None


def _coerce_limit(value: Any, *, default: int, maximum: int) -> int | None:
    raw = default if value in (None, "") else value
    try:
        limit = int(raw)
    except (TypeError, ValueError):
        return None
    if limit < 1 or limit > maximum:
        return None
    return limit


def _coerce_bool(value: Any, *, default: bool = False) -> bool:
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
    return default


async def _list_delegation_tickets(
    *,
    params: dict[str, Any],
    context: dict[str, Any] | None,
    ai_network_config: Any = None,
) -> dict[str, Any]:
    context = context or {}
    db = context.get("db")
    if db is None:
        return _error("데이터베이스 세션이 필요합니다.", "missing_db")
    user_id = parse_uuid_optional(context.get("user_id"))
    if user_id is None:
        return _error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")
    session_id = parse_uuid_optional(context.get("session_id"))
    if session_id is None:
        return _error("list_tickets에는 현재 session_id 컨텍스트가 필요합니다.", "missing_session_id")

    policy_error = await _enforce_ticket_read_policy(
        context,
        action="list_tickets",
        ai_network_config=ai_network_config,
    )
    if policy_error is not None:
        return policy_error

    limit, limit_error = _coerce_list_tickets_limit(
        params.get("limit", DELEGATION_OBLIGATION_DEFAULT_DISPLAY_LIMIT)
    )
    if limit_error is not None:
        return limit_error

    raw_tickets = await list_delegated_worker_activity_for_session(
        db=db,
        user_id=user_id,
        session_id=session_id,
        limit=limit,
    )
    tickets = [_compact_delegation_ticket_activity(ticket) for ticket in raw_tickets]
    terminal_unread_count = 0
    terminal_seen_count = 0
    terminal_delivered_count = 0
    processing_count = 0
    auto_wake_processing_count = 0
    manual_recovery_processing_count = 0

    for ticket in tickets:
        if ticket.get("terminal"):
            if ticket.get("unread"):
                terminal_unread_count += 1
            elif ticket.get("delivered_via_worker_fact"):
                terminal_delivered_count += 1
            else:
                terminal_seen_count += 1
        else:
            status = str(ticket.get("status") or "")
            if status.startswith("processing"):
                processing_count += 1
                if ticket.get("auto_wake_expected") is True:
                    auto_wake_processing_count += 1
                else:
                    manual_recovery_processing_count += 1
    progressing_count = sum(
        1
        for ticket in tickets
        if not ticket.get("terminal")
        and isinstance(ticket.get("progress"), dict)
        and ticket["progress"].get("current_step")
    )

    return {
        "success": True,
        "mode": "list_tickets",
        "count": len(tickets),
        "ledger_window": {
            "scope": "current_session_recent_activity",
            "ordering": "newest_first",
            "limit": limit,
            "max_limit": DELEGATION_OBLIGATION_MAX_DISPLAY_LIMIT,
            "limit_reached": len(tickets) >= limit,
        },
        "tickets": tickets,
        "guidance": {
            "fetch_required": "fetch_result",
            "delivered_via_worker_fact": "use_observed_worker_fact_result",
            "processing_auto_wake": "wait_for_worker_fact_no_poll",
            "active_work_owner": "worker",
        },
        "ledger_summary": {
            "terminal_unread": terminal_unread_count,
            "terminal_seen": terminal_seen_count,
            "terminal_delivered": terminal_delivered_count,
            "processing": processing_count,
            "auto_wake_processing": auto_wake_processing_count,
            "manual_recovery_processing": manual_recovery_processing_count,
            "progressing": progressing_count,
            "must_hold_dependent_final_answer": processing_count > 0,
            "can_recover_ticket_ids": True,
            "result_payload_included": False,
        },
    }


async def find_latest_active_delegated_ticket_id_for_session(
    *,
    db: Any,
    user_id: Any,
    session_id: Any,
    target_ai_id: Any | None = None,
) -> str | None:
    """Facade over the direct DB latest-active resolver so tests can patch one seam."""

    from kait_os_main.core.execution.delegation_obligation import (
        find_latest_active_delegated_ticket_id_for_session as resolver,
    )

    return await resolver(
        db=db,
        user_id=user_id,
        session_id=session_id,
        target_ai_id=target_ai_id,
    )


async def _resolve_latest_active_ticket_id(
    *,
    db: Any,
    user_id: Any,
    session_id: Any,
    target_ai_id: Any | None,
) -> str | None:
    return await find_latest_active_delegated_ticket_id_for_session(
        db=db,
        user_id=user_id,
        session_id=session_id,
        target_ai_id=parse_uuid_optional(target_ai_id),
    )


def _normalize_continue_route(value: Any) -> str:
    route = str(value or "immediate").strip().lower().replace("-", "_")
    if route in {"immediate", "queue", "steer"}:
        return route
    return ""



def _normalize_steer_intent(value: Any) -> str:
    return normalize_direct_actor_steer_intent(value)


async def _continue_delegation_ticket(
    *,
    params: dict[str, Any],
    context: dict[str, Any] | None,
    ai_network_config: Any = None,
) -> dict[str, Any]:
    context = context or {}
    db = context.get("db")
    if db is None:
        return _error("데이터베이스 세션이 필요합니다.", "missing_db")
    user_id = parse_uuid_optional(context.get("user_id"))
    if user_id is None:
        return _error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")

    requested_target_ai_id = parse_uuid_optional(params.get("target_ai_id"))
    ticket_id = parse_uuid_optional(params.get("ticket_id"))
    latest_active = _coerce_bool(params.get("latest_active"), default=False)
    if ticket_id is None and latest_active:
        parent_session_id = parse_uuid_optional(context.get("session_id"))
        if parent_session_id is None:
            return _error("latest_active=true에는 현재 session_id 컨텍스트가 필요합니다.", "missing_session_id")
        latest_ticket_id = await _resolve_latest_active_ticket_id(
            db=db,
            user_id=user_id,
            session_id=parent_session_id,
            target_ai_id=requested_target_ai_id,
        )
        ticket_id = parse_uuid_optional(latest_ticket_id)
        if ticket_id is None:
            return _error(
                "현재 세션에서 이어갈 active delegation ticket을 찾지 못했습니다. list_tickets로 ticket_id를 확인하거나 실행 중인 ticket_id를 직접 지정하세요.",
                "no_latest_active_ticket",
            )
    if ticket_id is None:
        return _error(
            "continue_ticket에는 ticket_id가 필요합니다. 현재 세션의 최신 활성 티켓을 쓰려면 latest_active=true를 명시하세요.",
            "missing_ticket_id",
        )

    state = await crud_execution_state.get_execution_state_for_user(db, ticket_id, user_id)
    if state is None:
        return _error(
            "이어갈 ticket_id 실행을 찾을 수 없거나 접근 권한이 없습니다. list_tickets로 현재 세션의 ticket_id를 확인하세요.",
            "ticket_not_found",
            ticket_id=str(ticket_id),
        )
    delegation = extract_delegation_obligation_metadata(getattr(state, "input_data", None))
    if not delegation:
        return _error(
            "해당 ticket_id는 ai_network delegation ticket이 아니므로 이어갈 수 없습니다.",
            "not_delegation_ticket",
            ticket_id=str(ticket_id),
        )

    worker_session_id = parse_uuid_optional(getattr(state, "session_id", None))
    worker_ai_id = parse_uuid_optional(delegation.get("target_ai_id") or getattr(state, "ai_instance_id", None))
    if worker_session_id is None or worker_ai_id is None:
        return _error(
            "기존 ticket에서 worker 세션/AI를 확인할 수 없어 이어갈 수 없습니다.",
            "ticket_continuation_unavailable",
            ticket_id=str(ticket_id),
        )
    if requested_target_ai_id is not None and requested_target_ai_id != worker_ai_id:
        return _error(
            "target_ai_id가 기존 ticket의 worker_ai_id와 다릅니다. 새 세션 위임이 아니라면 기존 ticket의 AI로 이어가야 합니다.",
            "target_ai_mismatch",
            ticket_id=str(ticket_id),
            worker_ai_id=str(worker_ai_id),
        )

    instruction = str(params.get("instruction") or "")
    if not instruction.strip():
        return _error("continue_ticket에는 instruction이 필요합니다.", "missing_instruction", ticket_id=str(ticket_id))

    route = _normalize_continue_route(params.get("route"))
    if not route:
        return _error(
            "route는 immediate/queue/steer 중 하나여야 합니다.",
            "invalid_continue_route",
            ticket_id=str(ticket_id),
        )

    if route == "steer":
        # route=queue needs a Parent session (the ticket's or the caller's);
        # a session-less caller (e.g. the MCP bridge) is only offered immediate.
        queue_route_available = (
            parse_uuid_optional(delegation.get("parent_session_id") or context.get("session_id")) is not None
        )
        attachment_routes = ["immediate", "queue"] if queue_route_available else ["immediate"]
        attachment_routes_text = "route=queue 또는 route=immediate" if queue_route_available else "route=immediate"
        attachment_routes_hint = "route=queue/immediate" if queue_route_available else "route=immediate"
        if "attachment_mode" in params:
            return _error(
                "route=steer는 검증된 delegation attachment transport를 사용하지 않으므로 attachment_mode를 지원하지 않습니다.",
                "steer_attachment_mode_unsupported",
                ticket_id=str(ticket_id),
                supported_routes=attachment_routes,
            )
        if params.get("attachments") not in (None, "", []):
            # Live input admission (runtime_wake_dispatch -> recursion input
            # injection) persists only the text into the worker model context;
            # attachments would be recorded but never shown to the worker model.
            # Fail closed instead of reporting a fake successful delivery.
            return _error(
                "route=steer는 첨부를 실행 중인 worker 모델에 전달하지 못하므로 attachments를 받을 수 없습니다. "
                f"첨부 없이 steer하거나, 첨부가 필요하면 {attachment_routes_text}를 사용하세요.",
                STEER_ATTACHMENTS_UNSUPPORTED_ERROR_CODE,
                hint=(
                    f"Send the steer text without attachments, or use {attachment_routes_hint} "
                    "so the verified delegation attachment transport delivers the files."
                ),
                ticket_id=str(ticket_id),
                supported_routes=attachment_routes,
            )
        steer_intent = _normalize_steer_intent(params.get("steer_intent"))
        if not steer_intent:
            return _error(
                "route=steer는 새 증거, worker 요청 입력, 범위·제약 교정, 중단·방향 전환 같은 예외적 live intervention에만 사용할 수 있으며 steer_intent가 필요합니다.",
                "steer_intent_required",
                hint="새 정보가 없다면 worker-owned 작업을 재촉하거나 결론을 강제하지 말고 notify auto-wake 또는 foreground wait를 사용하세요.",
                ticket_id=str(ticket_id),
                supported_steer_intents=sorted(_AI_NETWORK_STEER_INTENTS),
            )
        if str(getattr(state, "status", "") or "") != str(ExecutionStatus.RUNNING):
            return _error(
                "route=steer는 running 상태의 active ticket에만 사용할 수 있습니다.",
                "ticket_not_running",
                ticket_id=str(ticket_id),
                status=str(getattr(state, "status", "") or ""),
            )

        caller_ai_id, caller_error = _verify_ticket_caller(
            delegation,
            context,
            route="steer",
            ticket_id=ticket_id,
        )
        if caller_error is not None:
            return caller_error
        policy_error, _admission = await _enforce_ticket_write_policy(
            context,
            db=db,
            user_id=user_id,
            route="steer",
            ticket_id=ticket_id,
            worker_ai_id=worker_ai_id,
            instruction=instruction,
            steer_intent=steer_intent,
            ai_network_config=ai_network_config,
        )
        if policy_error is not None:
            return policy_error
        caller_ai_name = str(delegation.get("caller_ai_name") or "").strip() or None
        caller_ai_category = str(delegation.get("caller_ai_category") or "").strip() or None
        dispatch_result = await dispatch_existing_execution_input_wake(
            execution_id=ticket_id,
            user_message=instruction,
            attachments=[],
            metadata={
                "source": "ai_network_continue_ticket_steer",
                "continued_from_ticket_id": str(ticket_id),
                "worker_session_id": str(worker_session_id),
                "worker_ai_id": str(worker_ai_id),
                "route": "steer",
                "steer_intent": steer_intent,
                "actor": {
                    "kind": "resident_ai",
                    "origin": "ai_network_continue_ticket_steer",
                    "id": str(caller_ai_id),
                    "name": caller_ai_name,
                    "category": caller_ai_category,
                    "synthetic": True,
                },
            },
            source="ai_network_continue_ticket_steer",
        )
        return {
            "success": bool(dispatch_result.accepted),
            "mode": "continue_ticket",
            "route": "steer",
            "ticket_id": str(ticket_id),
            "worker_session_id": str(worker_session_id),
            "worker_ai_id": str(worker_ai_id),
            "new_ticket_created": False,
            "steering": {
                "accepted": bool(dispatch_result.accepted),
                "reason": dispatch_result.reason,
                "execution_id": str(dispatch_result.execution_id),
                "pending_count": dispatch_result.pending_count,
                "backend": dispatch_result.backend,
                "owner": "runtime_input_injection",
                "intent": steer_intent,
            },
        }

    if route == "queue":
        result_policy = str(params.get("result_policy") or "notify").strip().lower()
        if result_policy != "notify":
            return _error(
                "route=queue는 result_policy=notify만 지원합니다.",
                "queue_requires_notify_result_policy",
                ticket_id=str(ticket_id),
                supported_result_policies=["notify"],
            )
        # A follow-up is issued by the current authenticated parent invocation.
        # The older ticket owns worker-session/caller authority, not this new
        # notification destination. Mixing its old session with the current
        # execution ID creates an unconsumable cross-session parent capsule.
        parent_session_id = parse_uuid_optional(context.get("session_id"))
        if parent_session_id is None:
            return _error(
                "route=queue에는 parent_session_id 또는 현재 session_id 컨텍스트가 필요합니다.",
                "missing_parent_session_id",
                ticket_id=str(ticket_id),
            )
        caller_ai_id, caller_error = _verify_ticket_caller(
            delegation,
            context,
            route="queue",
            ticket_id=ticket_id,
        )
        if caller_error is not None:
            return caller_error
        # Early (facade-shaped) form of the launch owner's rule: an AI does not
        # queue new work into a worker session a person stopped. The launch
        # (delegation/runtime.launch_delegation_execution) re-checks it. A
        # pending HITL approval is not refused here: the queue waits for it
        # (delegation_queue dispatch hold) and launches after the approval's turn.
        restart_block = await find_worker_session_restart_block(
            db,
            session_id=worker_session_id,
            user_id=user_id,
            target_ai_id=worker_ai_id,
        )
        if restart_block is not None and restart_block.error_code == WORKER_SESSION_STOPPED_BY_OWNER_CODE:
            return _error(
                restart_block.message,
                restart_block.error_code,
                ticket_id=str(ticket_id),
                route="queue",
                **restart_block.details(),
            )
        parent_execution_id = str(context.get("execution_id") or "").strip()
        parent_tool_call_id = str(context.get("tool_call_id") or "").strip()
        parent_processor_id = str(context.get("processor_id") or "").strip()
        if not parent_execution_id or not parent_tool_call_id:
            return _error(
                "route=queue의 notify follow-up에는 parent execution_id와 tool_call_id linkage가 필요합니다.",
                "parent_notification_requires_parent_linkage",
                ticket_id=str(ticket_id),
                required_context_keys=["execution_id", "tool_call_id"],
            )
        # Delegation admission, read-only part (a refusal, so before the ask):
        # the follow-up runs at the worker session's recorded depth; the lane
        # count follows after the policy gate, right before the enqueue.
        # Owner: services/execution/delegation_admission.py.
        if ai_network_config is None:
            ai_network_config = await load_ai_network_config(context)
        queue_lane_admission, queue_admission_rejection = await plan_queued_follow_up_admission(
            db,
            user_id=user_id,
            caller_ai_id=caller_ai_id,
            worker_ai_id=worker_ai_id,
            worker_session_id=worker_session_id,
            context=context,
            config=ai_network_config,
            root_ticket_id=ticket_id,
        )
        if queue_admission_rejection is not None:
            return _error(
                queue_admission_rejection.message,
                queue_admission_rejection.error_code,
                ticket_id=str(ticket_id),
                route="queue",
                **queue_admission_rejection.facade_error_fields(),
            )
        queue_attachments = params.get("attachments") if isinstance(params.get("attachments"), list) else []
        requested_attachment_mode = params.get("attachment_mode")
        # Admission is final at enqueue time: the later launch runs without this
        # use-site projection. Every denial (including attachment mode) is decided
        # before the approval, and the approval (ask) is bound to this queue row.
        policy_error, admission = await _enforce_ticket_write_policy(
            context,
            db=db,
            user_id=user_id,
            route="queue",
            ticket_id=ticket_id,
            worker_ai_id=worker_ai_id,
            instruction=instruction,
            attachments=queue_attachments,
            requested_attachment_mode=requested_attachment_mode,
            ai_network_config=ai_network_config,
        )
        if policy_error is not None:
            return policy_error
        if admission is None or admission.effective_attachment_mode is None:  # pragma: no cover - gate invariant
            return _error(
                "continue_ticket queue admission did not return an attachment mode.",
                "queue_admission_unavailable",
                ticket_id=str(ticket_id),
            )
        effective_attachment_mode = admission.effective_attachment_mode
        normalized_requested_attachment_mode = (
            str(requested_attachment_mode or "").strip().lower().replace("-", "_") or None
        )
        if queue_lane_admission is not None:
            # Lane count under the tree mutex; the enqueue commit below ends the
            # transaction and releases it.
            lane_rejection = await queue_lane_admission.confirm(db)
            if lane_rejection is not None:
                rollback = getattr(db, "rollback", None)
                if callable(rollback):
                    await rollback()
                return _error(
                    lane_rejection.message,
                    lane_rejection.error_code,
                    ticket_id=str(ticket_id),
                    route="queue",
                    **lane_rejection.facade_error_fields(),
                )
        item = await enqueue_delegation_queue_item(
            db=db,
            user_id=user_id,
            parent_session_id=parent_session_id,
            worker_session_id=worker_session_id,
            worker_ai_id=worker_ai_id,
            root_ticket_id=ticket_id,
            after_ticket_id=ticket_id,
            instruction=instruction,
            attachments=queue_attachments,
            metadata={
                "source": "ai_network_continue_ticket",
                "route": "queue",
                "caller_ai_id": str(caller_ai_id),
                "parent_execution_id": parent_execution_id,
                "parent_tool_call_id": parent_tool_call_id,
                "parent_processor_id": parent_processor_id or None,
                "result_policy": "notify",
                "execution_mode": "async",
                "await_notification": True,
                "track_in_parent_session": True,
                "attachment_mode_requested": normalized_requested_attachment_mode,
                "attachment_mode_effective": effective_attachment_mode,
                "attachment_transport_caps": dict(admission.attachment_transport_caps or {}),
                "policy_admission": dict(admission.policy_admission),
            },
            commit=True,
        )
        dispatch = await dispatch_next_delegation_queue_item_if_idle(
            db=db,
            user_id=user_id,
            worker_session_id=worker_session_id,
            source="ai_network_continue_ticket_queue",
        )
        return {
            "success": True,
            "mode": "continue_ticket",
            "route": "queue",
            "ticket_id": str(ticket_id),
            "worker_session_id": str(worker_session_id),
            "worker_ai_id": str(worker_ai_id),
            "new_ticket_created": False,
            "queue": {
                "queued": True,
                "position": item.position,
                "dispatch": _compact_delegation_queue_dispatch(dispatch),
            },
        }

    # Same object-level rule as steer/queue (early, facade-shaped error). The
    # owner of the rule is delegate_task's explicit-session check, which also
    # covers raw delegate_task and queued launches. The write-policy gate is not
    # repeated here: delegate_task applies it (no double HITL).
    _immediate_caller_ai_id, caller_error = _verify_ticket_caller(
        delegation,
        context,
        route="immediate",
        ticket_id=ticket_id,
    )
    if caller_error is not None:
        return caller_error

    delegate_params: dict[str, Any] = {
        "target_ai_id": str(worker_ai_id),
        "instruction": instruction,
        "session_mode": "explicit",
        "session_id": str(worker_session_id),
        "continued_from_ticket_id": str(ticket_id),
    }
    if params.get("attachments") not in (None, ""):
        delegate_params["attachments"] = params.get("attachments")
    if "attachment_mode" in params:
        delegate_params["attachment_mode"] = params.get("attachment_mode")
    # await_notification is never a public continue_ticket field; it is only set
    # internally when background intent was normalized to a bounded wait.
    for key in ("result_policy", "sync_timeout_seconds", "wait_forever", "await_notification"):
        if key in params:
            delegate_params[key] = params[key]

    effective_result_policy = _apply_delegate_result_policy(delegate_params)
    if "result_policy" in delegate_params:
        return _error(
            "result_policy는 wait/notify/background 중 하나여야 합니다.",
            "invalid_result_policy",
            ticket_id=str(ticket_id),
        )

    result = await delegate_task(params=delegate_params, context=context)
    projected = _project_facade_result(
        action="delegate",
        result=result,
        result_policy=effective_result_policy,
    )
    if isinstance(projected, dict) and projected.get("success") is True:
        continuation = {
            "continued": True,
            "continued_from_ticket_id": str(ticket_id),
            "continued_worker_session_id": str(worker_session_id),
            "worker_ai_id": str(worker_ai_id),
            "new_ticket_id": projected.get("ticket_id"),
        }
        projected["continuation"] = continuation
        if latest_active:
            projected["resolved_from"] = "latest_active_ticket"
    return projected



_TICKET_CANCEL_CALLER_MESSAGE_BY_CODE = {
    DELEGATION_CALLER_MISSING_PROVENANCE_CODE: "cancel에는 현재 resident AI의 verified current_ai_id provenance가 필요합니다.",
    DELEGATION_CALLER_UNRECORDED_CODE: (
        "이 ticket에는 위임한 AI 기록(caller_ai_id)이 없어 AI가 멈출 수 없습니다. "
        "오너가 Studio에서 멈추거나, 결과를 기다리세요."
    ),
}


async def _enforce_ticket_control_policy(
    context: dict[str, Any],
    *,
    ticket_id: UUID,
    ai_network_config: Any = None,
) -> dict[str, Any] | None:
    """Stop-side gate for action=cancel: the fetch_delegation_result capability.

    Same key and switches as the primitive fetch_delegation_result
    request_cancel_if_processing (one capability, one switch): the
    ``dangerous_actions.fetch_delegation_result`` decision, ``fetch.enabled`` and
    ``fetch.allow_request_cancel_if_processing``. Deny decisions first, the
    ``ask`` approval last.
    """

    if ai_network_config is None:
        ai_network_config = await load_ai_network_config(context)
    policy_key = AI_NETWORK_POLICY_KEY_BY_ACTION["cancel"]
    subject = "ai_network(action='cancel')"
    denial = ai_network_policy_denial(
        ai_network_config,
        policy_key=policy_key,
        denied_subject=f"action {subject}",
        check_subsystem=True,
    )
    if denial is None:
        denial = ai_network_cancel_denial(ai_network_config, subject=f"action {subject}")
    if denial is not None:
        return _error(*denial, ticket_id=str(ticket_id))
    require_ai_network_approval(
        ai_network_config,
        context,
        policy_key=policy_key,
        skeleton_args={"action": "cancel", "ticket_id": str(ticket_id)},
        approval_subject=subject,
    )
    return None


def _terminal_ticket_cancel_payload(*, state: Any, ticket_id: UUID) -> dict[str, Any]:
    """Idempotent answer for a ticket that has already ended (AIP-151 style)."""

    from kait_os_main.core.execution.delegation_obligation import (
        delegation_parent_worker_fact_delivered,
        delegation_result_manually_consumed,
    )
    from kait_os_main.services.execution.liveness_policy import explicit_stop_actor

    input_data = getattr(state, "input_data", None)
    status = str(getattr(state, "status", "") or "")
    payload: dict[str, Any] = {
        "success": True,
        "mode": "cancel",
        "ticket_id": str(ticket_id),
        "status": status,
        "is_terminal": True,
        "cancel": {"outcome": "already_terminal", "changed": False},
    }
    actor = explicit_stop_actor(getattr(state, "error_info", None))
    if actor is not None:
        payload["stop_actor"] = {key: actor.get(key) for key in ("kind", "id", "surface") if actor.get(key)}
    # Same "unread" rule as the obligation projection (delegation_obligation):
    # neither fetched/consumed nor delivered to the parent as a worker_fact.
    result_unread = not delegation_result_manually_consumed(input_data) and not delegation_parent_worker_fact_delivered(
        input_data
    )
    payload["fetch_required"] = result_unread
    if result_unread:
        payload["next_action"] = "fetch_result"
        payload["message"] = (
            "This ticket had already ended; nothing was stopped. Its result has not been "
            "read yet: use ai_network(action='fetch_result') if you still need it."
        )
    else:
        payload["message"] = "This ticket had already ended; nothing was stopped."
    return payload


async def _cancel_delegation_ticket(
    *,
    params: dict[str, Any],
    context: dict[str, Any] | None,
    ai_network_config: Any = None,
) -> dict[str, Any]:
    """Stop one delegation ticket this AI created (cooperative, idempotent).

    Owner: services/execution/execution_cancel_request.py through the single
    delegation adapter (delegation/runtime.request_delegation_ticket_cancel).
    A running worker saves its partial output and then ends as interrupted; a
    pending ticket ends before it runs. Follow-ups queued behind the ticket when
    the stop was requested are cancelled; the parent is not woken for it.
    """

    context = context or {}
    db = context.get("db")
    if db is None:
        return _error("데이터베이스 세션이 필요합니다.", "missing_db")
    user_id = parse_uuid_optional(context.get("user_id"))
    if user_id is None:
        return _error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")
    ticket_id = parse_uuid_optional(params.get("ticket_id"))
    if ticket_id is None:
        return _error("cancel에는 멈출 ticket_id가 필요합니다.", "missing_ticket_id")
    reason_text: str | None = None
    if "reason" in params:
        raw_reason = params.get("reason")
        reason_text = " ".join(str(raw_reason).split()) if isinstance(raw_reason, str) else ""
        if not reason_text:
            return _error("reason은 비어 있지 않은 문자열이어야 합니다.", "invalid_cancel_reason", ticket_id=str(ticket_id))
        if len(reason_text) > _AI_NETWORK_CANCEL_REASON_MAX_CHARS:
            return _error(
                f"reason은 {_AI_NETWORK_CANCEL_REASON_MAX_CHARS}자 이하여야 합니다.",
                "invalid_cancel_reason",
                ticket_id=str(ticket_id),
                max_chars=_AI_NETWORK_CANCEL_REASON_MAX_CHARS,
            )

    policy_error = await _enforce_ticket_control_policy(
        context,
        ticket_id=ticket_id,
        ai_network_config=ai_network_config,
    )
    if policy_error is not None:
        return policy_error

    state = await crud_execution_state.get_execution_state_for_user(db, ticket_id, user_id)
    if state is None:
        return _error(
            "멈출 ticket_id 실행을 찾을 수 없거나 접근 권한이 없습니다. list_tickets로 현재 세션의 ticket_id를 확인하세요.",
            "ticket_not_found",
            ticket_id=str(ticket_id),
        )
    delegation = extract_delegation_obligation_metadata(getattr(state, "input_data", None))
    if not delegation:
        return _error(
            "해당 ticket_id는 ai_network delegation ticket이 아니므로 멈출 수 없습니다.",
            "not_delegation_ticket",
            ticket_id=str(ticket_id),
        )
    caller_ai_id = resolve_delegation_caller_ai_id(context)
    caller_failure = verify_delegation_ticket_caller(
        delegation,
        caller_ai_id,
        require_recorded_caller=True,
    )
    if caller_failure is not None or caller_ai_id is None:
        code = caller_failure.error_code if caller_failure is not None else DELEGATION_CALLER_MISSING_PROVENANCE_CODE
        message = _TICKET_CANCEL_CALLER_MESSAGE_BY_CODE.get(
            code,
            "현재 caller AI가 ticket의 canonical caller_ai_id와 다르므로 멈출 수 없습니다. 자신이 위임한 ticket만 멈출 수 있습니다.",
        )
        details = caller_failure.details() if caller_failure is not None else {}
        return _error(message, code, ticket_id=str(ticket_id), **details)

    status = str(getattr(state, "status", "") or "")
    if status not in (str(ExecutionStatus.PENDING), str(ExecutionStatus.RUNNING)):
        return await _terminal_ticket_cancel_response(db=db, state=state, ticket_id=ticket_id)

    outcome = await request_delegation_ticket_cancel(
        ticket_id=ticket_id,
        user_id=user_id,
        caller_ai_id=caller_ai_id,
        surface="ai_network_cancel",
        reason_text=reason_text,
        parent_execution_id=str(context.get("execution_id") or "").strip() or None,
        tool_call_id=str(context.get("tool_call_id") or "").strip() or None,
    )
    cohort_linked = bool(delegation.get("evidence_cohort")) or _is_cohort_linked_ticket(state)
    public_actor = _public_stop_actor(outcome.stop_actor)
    # The effective stop may be an earlier Owner stop (it outranks this one):
    # then the Owner's stop rules decide delivery, not the caller-cancel rule.
    stopped_by_this_ai = bool(
        public_actor is not None
        and public_actor.get("kind") == "resident_ai"
        and str(public_actor.get("id") or "").strip().lower() == str(caller_ai_id).lower()
    )
    if cohort_linked:
        delivery: dict[str, Any] = {"parent_wake": "cohort_barrier_owns", "fetch_required": False}
    elif stopped_by_this_ai:
        delivery = {"parent_wake": "suppressed", "fetch_required": False}
    else:
        delivery = {"parent_wake": "owner_stop"}
    if outcome.accepted and outcome.status_after == str(ExecutionStatus.INTERRUPTED):
        pending_payload: dict[str, Any] = {
            "success": True,
            "mode": "cancel",
            "ticket_id": str(ticket_id),
            "status": str(ExecutionStatus.INTERRUPTED),
            "is_terminal": True,
            "cancel": {"outcome": "cancelled_before_start", "changed": True},
            "delivery": delivery,
            "queue_effect": "queued_followups_before_stop_are_cancelled",
            "message": "The ticket was stopped before it started. Follow-ups queued behind it are cancelled.",
        }
        if public_actor is not None:
            pending_payload["stop_actor"] = public_actor
        return pending_payload
    if outcome.accepted:
        cancel_block: dict[str, Any] = {
            "outcome": "cancel_requested",
            "changed": not outcome.already_requested,
            "cooperative": True,
        }
        if outcome.already_requested:
            cancel_block["already_requested"] = True
        if stopped_by_this_ai or cohort_linked:
            message = (
                "Stop requested. The worker saves its partial output and then ends as interrupted; "
                "no parent wake is sent for this stop. Do not poll for it."
            )
        else:
            message = (
                "A person already stopped this ticket; the worker saves its partial output and then "
                "ends as interrupted. The Owner's stop decides what happens next."
            )
        payload: dict[str, Any] = {
            "success": True,
            "mode": "cancel",
            "ticket_id": str(ticket_id),
            "status": str(ExecutionStatus.RUNNING),
            "is_terminal": False,
            "cancel": cancel_block,
            "delivery": delivery,
            "queue_effect": "queued_followups_before_stop_are_cancelled",
            "message": message,
        }
        if public_actor is not None:
            payload["stop_actor"] = public_actor
        if outcome.notification_failed:
            payload["note"] = "The live stop signal was not delivered; the worker reads the durable stop at its next heartbeat."
        return payload

    refreshed = await crud_execution_state.get_execution_state_for_user(db, ticket_id, user_id)
    if refreshed is not None:
        refresh = getattr(db, "refresh", None)
        if callable(refresh):
            try:
                await refresh(refreshed)
            except Exception as exc:  # noqa: BLE001 - judge from the loaded row, say so
                _logger.warning(
                    "[ai_network.cancel] ticket reload after a non-accepted stop failed; using the loaded row: %s",
                    exc,
                )
    if refreshed is None:
        return _error(
            "멈출 ticket_id 실행을 찾을 수 없거나 접근 권한이 없습니다.",
            "ticket_not_found",
            ticket_id=str(ticket_id),
        )
    if str(getattr(refreshed, "status", "") or "") not in (str(ExecutionStatus.PENDING), str(ExecutionStatus.RUNNING)):
        return await _terminal_ticket_cancel_response(db=db, state=refreshed, ticket_id=ticket_id)
    return _error(
        "ticket 상태가 멈추는 도중에 바뀌었습니다. 같은 요청을 다시 보내세요.",
        "cancel_state_changed",
        retryable=True,
        ticket_id=str(ticket_id),
        status=str(getattr(refreshed, "status", "") or ""),
    )


def _public_stop_actor(actor: Any) -> dict[str, Any] | None:
    if not isinstance(actor, dict):
        return None
    return {key: actor.get(key) for key in ("kind", "id", "surface") if actor.get(key)}


def _is_cohort_linked_ticket(state: Any) -> bool:
    from kait_os_main.services.execution.delegation_evidence_cohort import extract_evidence_cohort_binding

    return extract_evidence_cohort_binding(getattr(state, "input_data", None)) is not None


async def _terminal_ticket_cancel_response(*, db: Any, state: Any, ticket_id: UUID) -> dict[str, Any]:
    from kait_os_main.services.execution.hitl_runtime_state import execution_awaits_hitl_decision

    if str(getattr(state, "status", "") or "") == str(ExecutionStatus.INTERRUPTED) and await execution_awaits_hitl_decision(
        db,
        state=state,
    ):
        # Parked for a person's approval: approving it may run it again, so it
        # is not "already ended" and an AI cannot withdraw the request.
        return _error(
            "이 ticket은 사람의 승인을 기다리며 멈춰 있어 AI가 취소할 수 없습니다. 승인되면 다시 실행될 수 있습니다.",
            "ticket_awaiting_approval",
            hint="Ask the Owner to decline the pending approval if this work must not run.",
            ticket_id=str(ticket_id),
            status=str(getattr(state, "status", "") or ""),
        )
    return _terminal_ticket_cancel_payload(state=state, ticket_id=ticket_id)


async def _list_delegation_queue(
    *,
    params: dict[str, Any],
    context: dict[str, Any] | None,
    ai_network_config: Any = None,
) -> dict[str, Any]:
    context = context or {}
    db = context.get("db")
    if db is None:
        return _error("데이터베이스 세션이 필요합니다.", "missing_db")
    user_id = parse_uuid_optional(context.get("user_id"))
    if user_id is None:
        return _error("유효한 user_id 컨텍스트가 필요합니다.", "missing_user_id")
    limit = _coerce_limit(params.get("limit"), default=20, maximum=20)
    if limit is None:
        return _error("limit은 1 이상 20 이하의 정수여야 합니다.", "invalid_limit")
    policy_error = await _enforce_ticket_read_policy(
        context,
        action="list_queue",
        ai_network_config=ai_network_config,
    )
    if policy_error is not None:
        return policy_error

    query_limit = limit + 1
    ticket_id = parse_uuid_optional(params.get("ticket_id"))
    if ticket_id is not None:
        state = await crud_execution_state.get_execution_state_for_user(db, ticket_id, user_id)
        if state is None:
            return _error("queue를 조회할 ticket_id를 찾을 수 없습니다.", "ticket_not_found", ticket_id=str(ticket_id))
        if not extract_delegation_obligation_metadata(getattr(state, "input_data", None)):
            return _error(
                "해당 ticket_id는 ai_network delegation ticket이 아니므로 queue를 조회할 수 없습니다.",
                "not_delegation_ticket",
                ticket_id=str(ticket_id),
            )
        worker_session_id = parse_uuid_optional(getattr(state, "session_id", None))
        if worker_session_id is None:
            return _error("ticket에서 worker_session_id를 확인할 수 없습니다.", "ticket_queue_unavailable", ticket_id=str(ticket_id))
        raw_items = await list_delegation_queue_items_for_worker_session(
            db=db,
            user_id=user_id,
            worker_session_id=worker_session_id,
            limit=query_limit,
        )
        items = [_compact_delegation_queue_item(item) for item in raw_items[:limit]]
        return {
            "success": True,
            "mode": "list_queue",
            "scope": "worker_session",
            "ticket_id": str(ticket_id),
            "count": len(items),
            "queue_window": {
                "ordering": "position_ascending",
                "limit": limit,
                "max_limit": 20,
                "limit_reached": len(raw_items) > limit,
            },
            "items": items,
        }

    parent_session_id = parse_uuid_optional(context.get("session_id"))
    if parent_session_id is None:
        return _error("list_queue에는 ticket_id 또는 현재 session_id 컨텍스트가 필요합니다.", "missing_queue_scope")
    raw_items = await list_delegation_queue_items_for_parent_session(
        db=db,
        user_id=user_id,
        parent_session_id=parent_session_id,
        limit=query_limit,
    )
    items = [_compact_delegation_queue_item(item) for item in raw_items[:limit]]
    return {
        "success": True,
        "mode": "list_queue",
        "scope": "parent_session",
        "count": len(items),
        "queue_window": {
            "ordering": "newest_first",
            "limit": limit,
            "max_limit": 20,
            "limit_reached": len(raw_items) > limit,
        },
        "items": items,
    }


def _allowed_keys_for_action(action: str) -> frozenset[str]:
    return _AI_NETWORK_ACTION_ALLOWED_KEYS.get(action, frozenset({"action"}))


def _unsupported_args_for_action(*, action: str, params: dict[str, Any]) -> list[str]:
    allowed_keys = _allowed_keys_for_action(action)
    return sorted(str(key) for key in params if str(key) not in allowed_keys)


def _unsupported_action_fields_error(*, action: str, unsupported_args: list[str]) -> dict[str, Any]:
    allowed_keys = _allowed_keys_for_action(action)
    return _error(
        f"Unsupported arguments for action '{action}': {unsupported_args}",
        "unsupported_arguments",
        action=action,
        allowed_args=sorted(allowed_keys),
        unsupported_args=unsupported_args,
    )


_FACADE_PUBLIC_TEXT_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("action 'scan_intelligence_network'", "action ai_network(action='lookup')"),
    ("action 'delegate_task'", "action ai_network(action='delegate')"),
    ("action 'fetch_delegation_result'", "action ai_network(action='fetch_result')"),
    (
        "scan_intelligence_network를 target_ai_id 없이 먼저 호출해 ai_instance_id를 사용하세요.",
        "ai_network(action='lookup')로 접근 가능한 ai_instance_id를 확인하세요.",
    ),
    (
        "scan_intelligence_network를 target_ai_id 없이 호출해 실제 ai_instance_id를 사용하세요.",
        "ai_network(action='lookup')로 실제 ai_instance_id를 확인하세요.",
    ),
    (
        "먼저 scan_intelligence_network를 target_ai_id 없이 호출해 ai_instance_id를 확인하세요.",
        "먼저 ai_network(action='lookup')로 ai_instance_id를 확인하세요.",
    ),
    ("scan_intelligence_network 결과", "ai_network(action='lookup') 결과"),
    ("scan_intelligence_network", "ai_network(action='lookup')"),
    ("delegate_task의 반환값 ticket_id", "ai_network(action='delegate')의 반환값 ticket_id"),
    ("delegate_task(sync)", "ai_network(action='delegate', result_policy='wait')"),
    ("delegate_task", "ai_network(action='delegate')"),
    ("fetch_delegation_result", "ai_network(action='fetch_result')"),
)


def _rewrite_facade_public_text(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _rewrite_facade_public_text(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_rewrite_facade_public_text(item) for item in value]
    if not isinstance(value, str):
        return value
    rewritten = value
    for old, new in _FACADE_PUBLIC_TEXT_REPLACEMENTS:
        rewritten = rewritten.replace(old, new)
    return rewritten


def _socialize_lookup_payload(payload: dict[str, Any]) -> None:
    if payload.get("success") is not True or "intelligences" not in payload:
        return
    mode = str(payload.get("mode") or "lookup")
    social_hint: dict[str, Any] = {
        "semantics": "ai_roster_lookup",
        "mode": mode,
    }
    if payload.get("count") == 0:
        social_hint["miss_reason"] = "No visible AI matched the requested lookup fields in the accessible network scope."
        social_hint["next_action"] = "broaden_query_or_list_visible_roster"
    if payload.get("truncated") and payload.get("next_cursor") is not None:
        social_hint["pagination"] = {
            "next_cursor": payload.get("next_cursor"),
            "next_action": "Repeat the same lookup with cursor=next_cursor.",
        }
    payload["social_hint"] = social_hint


def _canonicalize_facade_failure_payload(payload: dict[str, Any]) -> None:
    """Expose the manifest-declared structured error object as the sole public owner."""

    if payload.get("success") is not False and "error" not in payload and "error_code" not in payload:
        return

    error_value = payload.get("error")
    legacy_error_code = payload.pop("error_code", None)
    legacy_error_detail = payload.pop("error_detail", None)
    legacy_detail_fields = {
        key: payload.pop(key)
        for key in sorted(_AI_NETWORK_ERROR_DETAIL_FIELDS)
        if key in payload
    }
    error: dict[str, Any]
    if isinstance(error_value, dict):
        raw_error = dict(error_value)
        code = raw_error.pop("code", None) or raw_error.pop("error_code", None) or legacy_error_code
        message = raw_error.pop("message", None) or raw_error.pop("error", None) or code
        error = {
            "message": str(message or "ai_network request failed."),
        }
        if code not in (None, ""):
            error["code"] = str(code)
        for key in _AI_NETWORK_ERROR_OBJECT_FIELDS:
            if key in raw_error:
                error[key] = raw_error.pop(key)
        details: Any = raw_error.pop("details", None)
        if raw_error:
            if isinstance(details, dict):
                details = {**details, **raw_error}
            elif details is None:
                details = raw_error
            else:
                details = {"value": details, **raw_error}
        if legacy_error_detail not in (None, {}, []):
            if isinstance(details, dict) and isinstance(legacy_error_detail, dict):
                details = {**details, **legacy_error_detail}
            elif details is None:
                details = legacy_error_detail
        if legacy_detail_fields:
            if isinstance(details, dict):
                details = {**details, **legacy_detail_fields}
            elif details is None:
                details = legacy_detail_fields
            else:
                details = {"value": details, **legacy_detail_fields}
        if details not in (None, {}, []):
            error["details"] = details
    else:
        message = error_value if error_value not in (None, "") else legacy_error_code
        error = {"message": str(message or "ai_network request failed.")}
        if legacy_error_code not in (None, ""):
            error["code"] = str(legacy_error_code)
        details = legacy_error_detail if legacy_error_detail not in (None, {}, []) else None
        if legacy_detail_fields:
            if isinstance(details, dict):
                details = {**details, **legacy_detail_fields}
            elif details is None:
                details = legacy_detail_fields
            else:
                details = {"value": details, **legacy_detail_fields}
        if details not in (None, {}, []):
            error["details"] = details

    # Flat primitive failures (delegate_task's ``_error``) carry retry guidance
    # at the top level. The error object is the sole public owner of these keys
    # (UTCP_DEVELOPER_GUIDE error contract), so lift them for both shapes; a
    # value already inside a structured error wins.
    for key in _AI_NETWORK_ERROR_OBJECT_FIELDS:
        if key in payload:
            value = payload.pop(key)
            if key not in error and value is not None:
                error[key] = value

    payload["error"] = error



def _strip_duplicate_delivered_fetch_result(payload: dict[str, Any]) -> None:
    """Keep ai_network.fetch_result from creating a second full-result surface after worker_fact delivery."""

    guard = payload.get("fetch_duplicate_guard")
    if not isinstance(guard, dict) or guard.get("triggered") is not True:
        return
    payload.pop("final_output", None)
    payload.pop("output_text", None)
    payload["already_delivered_via_worker_fact"] = True
    payload["result_payload_omitted"] = True
    payload["result_payload_omitted_reason"] = "already_delivered_via_worker_fact"
    payload["message"] = guard.get("message") or (
        "This worker result was already delivered via worker_fact; fetch_result is an audit/status read."
    )


def _project_fetch_result_consumption(payload: dict[str, Any]) -> None:
    claim = payload.get("result_consumption")
    if not isinstance(claim, dict):
        return
    disposition = str(claim.get("continuation_disposition") or "").strip().lower()
    public_delivery_state = {
        # This claim arbitrates linked continuation creation; a journal fact
        # may already exist and is fenced separately at runtime admission.
        "creation_suppressed": "continuation_creation_suppressed",
        "continuation_suppressed": "cancelled_before_start",
        "already_running": "already_running",
        "already_terminal": "already_terminal",
    }.get(disposition, "unknown")
    payload["result_consumption"] = {
        "state": str(claim.get("consumption_state") or "consumed"),
        "automatic_delivery": public_delivery_state,
    }


def _project_facade_result(
    *,
    action: str,
    result: dict[str, Any],
    result_policy: str | None = None,
    parent_disposition: str | None = None,
) -> dict[str, Any]:
    """Keep primitive internals out of ai_network's public facade payload."""

    if not isinstance(result, dict):
        return result
    payload = dict(result)
    _canonicalize_facade_failure_payload(payload)
    for key in ("error", "message", "summary"):
        if key in payload:
            payload[key] = _rewrite_facade_public_text(payload.get(key))

    if action == "lookup":
        _socialize_lookup_payload(payload)

    if action == "delegate" and result_policy == "notify":
        return _project_notify_delegate_ack(
            payload,
            parent_disposition=parent_disposition,
        )

    if action == "fetch_result":
        worker_ai_id = payload.get("worker_ai_id") or payload.get("target_ai_id")
        if worker_ai_id not in (None, ""):
            payload["worker_ai_id"] = str(worker_ai_id)
        worker_name = payload.get("worker_name")
        if worker_name in (None, "") and isinstance(payload.get("worker"), dict):
            worker_name = payload["worker"].get("name")
        if worker_name not in (None, ""):
            payload["worker_name"] = str(worker_name)

    if action == "fetch_result":
        _strip_duplicate_delivered_fetch_result(payload)
        _project_fetch_result_consumption(payload)

    tracking_marker = payload.get("delegation_tracking")
    if isinstance(tracking_marker, dict):
        compact_marker = dict(tracking_marker)
        if compact_marker.get("ticket_id") == payload.get("ticket_id"):
            compact_marker.pop("ticket_id", None)
        if compact_marker:
            payload["delegation_tracking"] = compact_marker
        else:
            payload.pop("delegation_tracking", None)
    return payload


def _apply_delegate_result_policy(params: dict[str, Any]) -> str:
    """Translate high-level result responsibility into canonical delegate args.

    Omitted/default result_policy is the normal async notify contract: launch the
    worker and keep parent-session tracking so a terminal worker_fact can return
    to the originating conversation when runtime linkage is available. Explicit
    notify is stricter and asks the primitive to fail closed if the parent
    continuation linkage is missing. A ``wait`` whose observer timeout expires
    is promoted by delegate_task to worker_fact auto-wake for the same ticket
    when the call has parent execution linkage (owner:
    services/execution/session_continuation_admission.py).
    """
    raw_policy_present = "result_policy" in params
    policy = str(params.pop("result_policy", "") or "").strip().lower()
    if policy in {"", "default"}:
        params.setdefault("execution_mode", "async")
        params.setdefault("track_in_parent_session", True)
        params.setdefault("await_notification", True)
        return "notify"
    if policy == "wait":
        params.setdefault("execution_mode", "sync")
        return "wait"
    if policy == "notify":
        params.setdefault("execution_mode", "async")
        params.setdefault("track_in_parent_session", True)
        if raw_policy_present:
            params.setdefault("await_notification", True)
        return "notify"
    if policy == "background":
        params.setdefault("execution_mode", "async")
        params.setdefault("track_in_parent_session", False)
        params.setdefault("await_notification", False)
        return "background"
    params["result_policy"] = policy
    return policy


async def ai_network(
    params: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Action facade over the existing AI-network primitives.

    This wrapper is intentionally minus-dominant: it does not introduce a new
    orchestration owner. It removes one public surface split by dispatching to
    the existing scan_intelligence_network/delegate_task/fetch_delegation_result
    handlers, so their AI_NETWORK_CONFIG policy, HITL tool names, delegation
    obligation tracking, and result envelopes remain the source of truth.
    """

    original_params = dict(params or {})

    for field in _AI_NETWORK_INTERNAL_TRANSPORT_FIELDS:
        original_params.pop(field, None)
    effective_result_policy: str | None = None
    effective_parent_disposition: str | None = None
    raw_params = dict(original_params)
    action = normalize_ai_network_action(raw_params.pop("action", None))
    if action is None:
        return _error(
            _AI_NETWORK_INVALID_ACTION_MESSAGE,
            "invalid_action",
        )

    # Defense in depth for every current and future action: the master switch is
    # checked before any action-specific validation or owner call.
    ai_network_config = await load_ai_network_config(context)
    master_switch_denial = ai_network_master_switch_denial(
        ai_network_config,
        subject=f"ai_network(action='{action}')",
    )
    if master_switch_denial is not None:
        return _error(*master_switch_denial)

    unsupported_args = _unsupported_args_for_action(action=action, params=original_params)
    if unsupported_args:
        return _unsupported_action_fields_error(action=action, unsupported_args=unsupported_args)

    original_params, options_error = _normalize_facade_options(action=action, params=original_params)
    if options_error is not None:
        return options_error
    raw_params = dict(original_params)
    raw_params.pop("action", None)

    if action == "lookup":
        raw_params, target_error = _normalize_lookup_target_ids(raw_params)
        if target_error is not None:
            return target_error
        await _apply_lookup_social_projection(params=raw_params, context=context)
    elif action == "delegate":
        raw_params, target_error = _normalize_delegate_target(raw_params)
        if target_error is not None:
            return target_error

    if action == "delegate_batch":
        return await _delegate_batch(params=raw_params, context=context, ai_network_config=ai_network_config)
    if action == "collect_batch":
        return await _collect_batch(params=raw_params, context=context, ai_network_config=ai_network_config)
    if action == "continue_ticket":
        return await _continue_delegation_ticket(
            params=raw_params,
            context=context,
            ai_network_config=ai_network_config,
        )
    if action == "open_tickets":
        return await _open_delegation_tickets(
            params=raw_params,
            context=context,
            ai_network_config=ai_network_config,
        )
    if action == "list_tickets":
        return await _list_delegation_tickets(
            params=raw_params,
            context=context,
            ai_network_config=ai_network_config,
        )
    if action == "list_queue":
        return await _list_delegation_queue(
            params=raw_params,
            context=context,
            ai_network_config=ai_network_config,
        )
    if action == "cancel":
        return await _cancel_delegation_ticket(
            params=raw_params,
            context=context,
            ai_network_config=ai_network_config,
        )

    handlers: dict[str, Callable[[dict[str, Any] | None, dict[str, Any] | None], Awaitable[dict[str, Any]]]] = {
        "lookup": scan_intelligence_network,
        "delegate": delegate_task,
        "fetch_result": fetch_delegation_result,
    }
    handler = handlers.get(action)
    if handler is None:  # defensive guard for future edit mistakes
        return _error(
            _AI_NETWORK_INVALID_ACTION_MESSAGE,
            "invalid_action",
        )

    if action == "delegate":
        raw_parent_disposition_present = "parent_disposition" in raw_params
        raw_parent_disposition = str(raw_params.pop("parent_disposition", "") or "").strip().lower()
        effective_result_policy = _apply_delegate_result_policy(raw_params)
        if "result_policy" in raw_params:
            return _error(
                "result_policy는 wait/notify/background 중 하나여야 합니다.",
                "invalid_result_policy",
            )
        if raw_parent_disposition and raw_parent_disposition not in _AI_NETWORK_PARENT_DISPOSITIONS:
            return _error(
                "parent_disposition은 continue_independent/yield_until_result 중 하나여야 합니다.",
                "invalid_parent_disposition",
            )
        if raw_parent_disposition_present and effective_result_policy != "notify":
            return _error(
                "parent_disposition은 result_policy=notify에서만 사용할 수 있습니다.",
                "parent_disposition_requires_notify",
            )
        if effective_result_policy == "notify":
            effective_parent_disposition = raw_parent_disposition or "continue_independent"

    handler_context = context
    if action == "delegate" and effective_parent_disposition is not None:
        handler_context = dict(context or {})
        handler_context[AI_NETWORK_PARENT_DISPOSITION_CONTEXT_KEY] = effective_parent_disposition

    if action == "fetch_result":
        # Public fetch_result is a terminal-result consumption claim, never a passive lookup.
        raw_params["mark_seen"] = True

    result = await handler(params=raw_params, context=handler_context)
    return _project_facade_result(
        action=action,
        result=result,
        result_policy=effective_result_policy,
        parent_disposition=effective_parent_disposition,
    )
