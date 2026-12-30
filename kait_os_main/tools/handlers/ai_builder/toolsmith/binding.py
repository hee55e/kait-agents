"""Toolsmith processor-tool binding handlers."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

from kait_os_main.core.common.env_flags import env_int
from kait_os_main.core.system import path_provider as app_paths
from kait_os_main.tools.tool_aliases import canonicalize_tool_name

from .contracts import (
    TS_BIND_FAILED,
    TS_DB_UNAVAILABLE,
    TS_TOOL_NOT_FOUND,
    TS_VALIDATION_FAILED,
    toolsmith_noop_envelope,
    toolsmith_public_handler,
    unwrap_toolsmith_data,
)
from .shared_context import get_context_with_fallback
from .tool_manager_policy import (
    category_allowed_by_prefixes,
    enforce_tool_manager_action_policy,
    resolve_tool_category_for_policy,
)

logger = logging.getLogger(__name__)

_HARD_REMOVED_TOOLSMITH_TOOLS: set[str] = {
    "create_user_tool",
    "update_user_tool",
    "unbind_tool_from_processor",
}

_BINDING_RETRY_ATTEMPTS = env_int("KAIT_TOOLSMITH_BINDING_RETRY_ATTEMPTS", 3, minimum=1)
_BINDING_RETRY_BASE_DELAY_MS = env_int("KAIT_TOOLSMITH_BINDING_RETRY_BASE_DELAY_MS", 30, minimum=1)
_BINDING_LOCK_TIMEOUT_MS = env_int("KAIT_TOOLSMITH_BINDING_LOCK_TIMEOUT_MS", 30000, minimum=100)
_RETRYABLE_BINDING_ERROR_MARKERS: tuple[str, ...] = (
    "database is locked",
    "tool execution lock timeout",
    "distributed lock timeout",
    "deadlock",
    "serialization failure",
    "could not serialize access",
    "could not obtain lock",
    "lock wait timeout",
    "lock timeout",
)


@asynccontextmanager
async def _processor_binding_guard(
    processor_id: UUID,
    *,
    context: dict[str, Any] | None = None,
    db_session: Any = None,
    action: str | None = None,
) -> Any:
    from kait_os_main.services.tools.execution_lock import acquire_tool_execution_guard

    context_map = context if isinstance(context, dict) else {}
    user_scope = str(context_map.get("user_id") or "anonymous").strip() or "anonymous"
    lock_key = f"user={user_scope}|tool=toolsmith_binding|processor_id={processor_id}"
    db_for_lock = db_session if db_session is not None else context_map.get("db")
    distributed_enabled = _can_use_distributed_execution_lock(db_for_lock)

    async with acquire_tool_execution_guard(
        key=lock_key,
        timeout_ms=_BINDING_LOCK_TIMEOUT_MS,
        db_session=db_for_lock,
        distributed=distributed_enabled,
    ):
        if action:
            logger.debug(
                "[Toolsmith] processor binding guard acquired: processor=%s action=%s distributed=%s",
                processor_id,
                action,
                distributed_enabled,
            )
        yield


def _is_retryable_binding_error(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):
        return True

    text = str(exc).strip().lower()
    if any(marker in text for marker in _RETRYABLE_BINDING_ERROR_MARKERS):
        return True

    orig = getattr(exc, "orig", None)
    if orig is None:
        return False
    orig_text = str(orig).strip().lower()
    return any(marker in orig_text for marker in _RETRYABLE_BINDING_ERROR_MARKERS)


async def _rollback_safely(db: Any) -> None:
    rollback_fn = getattr(db, "rollback", None)
    if not callable(rollback_fn):
        return
    try:
        await rollback_fn()
    except Exception as rollback_exc:
        logger.debug("[Toolsmith] rollback skipped during retry handling: %s", rollback_exc)


async def _run_binding_operation_with_retry(
    *,
    db: Any,
    operation_name: str,
    runner: Callable[[], Awaitable[Any]],
) -> Any:
    for attempt in range(1, _BINDING_RETRY_ATTEMPTS + 1):
        try:
            return await runner()
        except Exception as exc:
            if attempt >= _BINDING_RETRY_ATTEMPTS or not _is_retryable_binding_error(exc):
                raise

            await _rollback_safely(db)
            backoff_sec = (_BINDING_RETRY_BASE_DELAY_MS * attempt) / 1000.0
            logger.warning(
                "[Toolsmith] Retrying %s after transient lock error (%s/%s): %s",
                operation_name,
                attempt,
                _BINDING_RETRY_ATTEMPTS,
                exc,
            )
            await asyncio.sleep(backoff_sec)

    raise RuntimeError(f"{operation_name} retry loop exhausted")


def _supports_select_for_update(db: Any) -> bool:
    try:
        bind = db.get_bind()
        dialect_name = getattr(getattr(bind, "dialect", None), "name", "") or ""
    except Exception:
        dialect_name = ""
    return str(dialect_name).lower() not in {"sqlite"}


def _can_use_distributed_execution_lock(db_session: Any) -> bool:
    if db_session is None:
        return False
    get_bind = getattr(db_session, "get_bind", None)
    if not callable(get_bind):
        return False
    try:
        bind = get_bind()
    except Exception:
        return False
    return bind is not None


def _resolve_caller_user_id(context: dict[str, Any]) -> UUID | None:
    raw_user_id = context.get("user_id")
    if raw_user_id is None:
        current_user = context.get("current_user") or context.get("user")
        raw_user_id = getattr(current_user, "user_id", None) if current_user is not None else None
    if raw_user_id is None:
        from kait_os_main.tools.tool_context import get_current_processor

        current_processor = get_current_processor()
        raw_user_id = getattr(current_processor, "user_id", None) if current_processor is not None else None
    if raw_user_id is None:
        return None
    try:
        return raw_user_id if isinstance(raw_user_id, UUID) else UUID(str(raw_user_id))
    except (TypeError, ValueError):
        return None


async def _select_processor_unit(
    *,
    db: Any,
    processor_id: UUID,
    user_id: UUID,
    for_update: bool,
) -> Any | None:
    from sqlalchemy import select

    from kait_os_main.db_models.cognitive_architecture import ProcessorUnit

    stmt = select(ProcessorUnit).where(
        ProcessorUnit.processor_id == processor_id,
        ProcessorUnit.user_id == user_id,
    )
    if for_update and _supports_select_for_update(db):
        stmt = stmt.with_for_update()
    result = await db.execute(stmt)
    processor = result.scalar_one_or_none()
    if processor is None or getattr(processor, "user_id", None) != user_id:
        return None
    return processor


async def _persist_allowed_tools(*, db: Any, processor: Any, allowed_tools: list[str]) -> None:
    normalized_tools = list(allowed_tools)
    processor.allowed_tools = normalized_tools
    config = getattr(processor, "config", None)
    if isinstance(config, dict):
        processor.config = {**config, "tools": normalized_tools}
    flush_fn = getattr(db, "flush", None)
    if callable(flush_fn):
        await flush_fn()


def _resolve_processor_id(params: dict[str, Any], context: dict[str, Any]) -> Any:
    processor_id = params.get("processor_id") or context.get("processor_id")

    from kait_os_main.tools.tool_context import get_current_processor

    current_processor = get_current_processor()
    current_processor_id = getattr(current_processor, "processor_id", None) if current_processor else None
    current_ai_instance_id = context.get("ai_instance_id") or context.get("current_ai_id")

    if processor_id:
        normalized_processor_id = str(processor_id).strip()
        normalized_current_ai_id = str(current_ai_instance_id).strip() if current_ai_instance_id else ""
        if (
            normalized_processor_id
            and normalized_current_ai_id
            and normalized_processor_id == normalized_current_ai_id
            and current_processor_id is not None
        ):
            return current_processor_id
        return processor_id

    if current_processor_id is not None:
        return current_processor_id
    return None


def _resolve_processor_hint_message(params: dict[str, Any], context: dict[str, Any]) -> str | None:
    explicit_processor_id = str(params.get("processor_id") or "").strip()
    if not explicit_processor_id:
        return None

    current_ai_instance_id = str(context.get("ai_instance_id") or context.get("current_ai_id") or "").strip()
    if current_ai_instance_id and explicit_processor_id == current_ai_instance_id:
        return (
            "processor_id에는 ai_instance_id가 아니라 processor_id가 들어가야 합니다. "
            "현재 self를 의미했다면 processor_id를 생략해도 됩니다."
        )
    return None


def _merge_hint(payload: dict[str, Any], hint: str | None) -> dict[str, Any]:
    if not hint:
        return payload
    data = payload.get("data")
    if not isinstance(data, dict):
        data = {}
        payload["data"] = data
    data.setdefault("hint", hint)
    return payload


def _normalize_profile_name(value: str | None) -> str:
    profile = str(value or "").strip().lower()
    if profile == "core":
        return "agent_minimal"
    if profile == "extended":
        return "agent_extended"
    return profile


def _try_resolve_system_tool_name_fast(tool_name: str) -> str | None:
    """
    bind 핫패스용 빠른 시스템 도구 해석.
    구현/유저 env/usability 조회 없이 lazy metadata 레지스트리만 사용한다.
    """
    requested = str(tool_name or "").strip()
    if not requested:
        return None

    canonical_name = canonicalize_tool_name(requested)

    try:
        from kait_os_main.tools.lazy_tool_registry import lazy_registry
        from kait_os_main.tools.tool_visibility import is_public_tool_metadata

        metadata_registry = lazy_registry.metadata_registry or {}
        canonical_metadata = metadata_registry.get(canonical_name)
        if canonical_metadata is not None and is_public_tool_metadata(canonical_metadata):
            return canonical_name
        requested_metadata = metadata_registry.get(requested)
        if requested_metadata is not None and is_public_tool_metadata(requested_metadata):
            return canonicalize_tool_name(requested)
    except Exception as exc:
        logger.debug("[Toolsmith] fast tool resolve skipped: %s", exc)

    return None


def _resolve_toolsmith_category_json() -> Path | None:
    categories_dir = app_paths.get_package_root() / "utcp" / "categories"
    preferred = categories_dir / "ai_builder" / "toolsmith" / "category.json"
    if preferred.exists():
        return preferred

    fallback_candidate: Path | None = None
    try:
        for category_json in categories_dir.rglob("category.json"):
            try:
                with open(category_json, encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                continue

            category_name = str(data.get("name", "")).strip().lower()
            if category_name == "toolsmith":
                return category_json

            try:
                rel = category_json.parent.relative_to(categories_dir)
            except Exception:
                continue
            if rel.parts and str(rel.parts[-1]).strip().lower() == "toolsmith" and fallback_candidate is None:
                fallback_candidate = category_json
    except Exception as exc:
        logger.debug("[Toolsmith] Failed to scan categories for toolsmith metadata: %s", exc)

    return fallback_candidate


def _load_toolsmith_profiles() -> tuple[dict[str, set[str]], set[str]]:
    try:
        category_json = _resolve_toolsmith_category_json()
        if category_json is None or not category_json.exists():
            return {}, set()

        with open(category_json, encoding="utf-8") as f:
            category_info = json.load(f)

        raw_profiles = category_info.get("profiles")
        if not isinstance(raw_profiles, dict):
            return {}, set()

        profiles: dict[str, set[str]] = {}
        full_set: set[str] = set()
        for key, profile_obj in raw_profiles.items():
            if not isinstance(profile_obj, dict):
                continue
            tools = profile_obj.get("tools")
            if not isinstance(tools, list):
                continue
            normalized_tools = {str(name).strip() for name in tools if isinstance(name, str) and str(name).strip()}
            profile_name = str(key).strip().lower()
            if not profile_name:
                continue
            profiles[profile_name] = normalized_tools
            full_set.update(normalized_tools)
        return profiles, full_set
    except Exception as exc:
        logger.warning("[Toolsmith] Failed to load toolsmith profiles: %s", exc)
        return {}, set()


def _resolve_visibility(
    *,
    tool_names: list[str],
    requested_profile: str | None,
    advanced_mode: bool,
) -> dict[str, Any]:
    profiles, toolsmith_full_set = _load_toolsmith_profiles()
    if not profiles:
        return {
            "profile": None,
            "advanced_mode": advanced_mode,
            "visible_names": list(tool_names),
            "hidden_names": [],
            "visibility_mode": "no_profile_data",
            "message": "profile data unavailable; all bound tools are visible",
            "supported_profiles": [],
        }

    supported_profiles = sorted(profiles.keys())
    default_profile = "full" if advanced_mode and "full" in profiles else "agent_minimal" if "agent_minimal" in profiles else supported_profiles[0]

    requested = _normalize_profile_name(requested_profile)
    profile_for_visibility = requested or default_profile
    forced_minimal = False
    invalid_profile = False

    if profile_for_visibility not in profiles:
        invalid_profile = bool(profile_for_visibility)
        profile_for_visibility = default_profile

    if not advanced_mode and profile_for_visibility in {"full", "agent_extended"} and "agent_minimal" in profiles:
        forced_minimal = True
        profile_for_visibility = "agent_minimal"

    visible_set = profiles.get(profile_for_visibility, set())
    removed_set = _HARD_REMOVED_TOOLSMITH_TOOLS
    visible_names = [
        name
        for name in tool_names
        if name not in removed_set and (name not in toolsmith_full_set or name in visible_set)
    ]
    hidden_names = [
        name
        for name in tool_names
        if name in removed_set or (name in toolsmith_full_set and name not in visible_set)
    ]

    visibility_mode = "all_bound_visible"
    message = "all bound tools are visible"
    if hidden_names:
        visibility_mode = "masked_by_profile"
        message = "tools are hidden by profile filter only; they are still bound"
    removed_hidden = [name for name in hidden_names if name in removed_set]
    if removed_hidden:
        visibility_mode = "contains_removed_tools"
        message = "hard-removed toolsmith tools are still bound; unbind/cleanup is required"

    notes: list[str] = []
    if forced_minimal:
        notes.append("advanced_mode=false에서는 full/agent_extended 요청이 agent_minimal로 강등됩니다.")
    if invalid_profile and requested:
        notes.append(f"지원하지 않는 profile '{requested}' 요청으로 기본 profile '{profile_for_visibility}'를 사용했습니다.")
    if removed_hidden:
        notes.append(f"하드 제거된 도구가 바인딩에 남아 있습니다: {sorted(removed_hidden)}")

    return {
        "profile": profile_for_visibility,
        "advanced_mode": advanced_mode,
        "visible_names": visible_names,
        "hidden_names": hidden_names,
        "visibility_mode": visibility_mode,
        "message": message,
        "supported_profiles": supported_profiles,
        "notes": notes,
        "removed_hidden_tools": sorted(removed_hidden),
    }


def _build_processor_tools_response(
    *,
    processor_id: UUID,
    processor_name: str,
    tools: list[Any],
    visible_tools: list[Any],
    hidden_tools: list[str],
    visibility: dict[str, Any],
    reconciliation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "processor_id": str(processor_id),
        "processor_name": processor_name,
        "tools": tools,
        "count": len(tools),
        "bound_count": len(tools),
        "visible_count": len(visible_tools),
        "visibility": {
            "mode": visibility.get("visibility_mode"),
            "profile": visibility.get("profile"),
            "advanced_mode": bool(visibility.get("advanced_mode", False)),
            "message": visibility.get("message"),
            "supported_profiles": visibility.get("supported_profiles", []),
            "notes": visibility.get("notes", []),
            "removed_hidden_tools": visibility.get("removed_hidden_tools", []),
        },
    }
    if visible_tools != tools:
        payload["visible_tools"] = visible_tools
    if hidden_tools:
        payload["hidden_tools"] = hidden_tools
    if isinstance(reconciliation, dict):
        payload["reconciliation"] = reconciliation
    return payload


def _policy_enforced_context(context: dict[str, Any]) -> dict[str, Any]:
    internal_context = dict(context or {})
    internal_context["_tool_manager_policy_already_enforced"] = True
    return internal_context

async def _validate_binding_target_category_policy(
    *,
    tool_name: str,
    context: dict[str, Any] | None,
    config: Any,
) -> dict[str, Any] | None:
    prefixes = getattr(getattr(config, "binding", None), "allowed_tool_category_prefixes", [])
    if not prefixes:
        return None
    category = await resolve_tool_category_for_policy(tool_name=tool_name, context=context)
    if category_allowed_by_prefixes(category, prefixes):
        return None
    return {
        "error": "TOOL_MANAGER_CONFIG denied this tool target category.",
        "error_code": TS_VALIDATION_FAILED,
        "tool_name": tool_name,
        "category": category,
    }

@toolsmith_public_handler(default_error_code=TS_BIND_FAILED)
async def bind_tool_to_processor(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    tool_name = str(params.get("tool_name", "")).strip()
    if not tool_name:
        return {"error": "tool_name is required", "error_code": TS_VALIDATION_FAILED}

    context = get_context_with_fallback(context)
    config, policy_error = await enforce_tool_manager_action_policy(
        action="bind",
        params=params,
        context=context,
        tool_name="bind_tool_to_processor",
    )
    if policy_error is not None:
        return policy_error
    category_error = await _validate_binding_target_category_policy(
        tool_name=tool_name,
        context=context,
        config=config,
    )
    if category_error is not None:
        return category_error

    db = context.get("db")
    if not db:
        return {"error": "Database session not available", "error_code": TS_DB_UNAVAILABLE}

    caller_user_id = _resolve_caller_user_id(context)
    if caller_user_id is None:
        return {"error": "Valid user_id context is required", "error_code": TS_VALIDATION_FAILED}
    context = {**context, "user_id": str(caller_user_id)}

    processor_id = _resolve_processor_id(params, context)
    if not processor_id:
        return {"error": "processor_id not available. Omit processor_id to use the current processor/self when available.", "error_code": TS_BIND_FAILED}

    if isinstance(processor_id, str):
        try:
            processor_id = UUID(processor_id)
        except ValueError:
            return {"error": f"Invalid processor_id format: {processor_id}", "error_code": TS_VALIDATION_FAILED}

    resolved_tool_name = _try_resolve_system_tool_name_fast(tool_name)
    if not resolved_tool_name:
        from .discovery import get_tool_info

        # bind 경로에서는 usability 계산(DB env 조회)이 필요 없으므로 최소 조회 모드 사용.
        # MCP UI/legacy payload는 provider-native tool name과 server id를 보낼 수 있으므로
        # server/connector 힌트를 그대로 전달해 canonical UserTool.name으로 수렴시킨다.
        info_env = await get_tool_info(
            {
                "tool_name": tool_name,
                "skip_usability": True,
                "connector_id": params.get("connector_id") or params.get("server_id") or params.get("serverId"),
            },
            _policy_enforced_context(context),
        )
        info_ok, _info_data, _err_code, err_message = unwrap_toolsmith_data(info_env)
        if not info_ok or not isinstance(_info_data, dict):
            return {"error": err_message or "Tool lookup failed", "error_code": TS_TOOL_NOT_FOUND}
        resolved_tool_name = canonicalize_tool_name(str(_info_data.get("name") or tool_name).strip())
        if not resolved_tool_name:
            resolved_tool_name = canonicalize_tool_name(tool_name)

    try:
        from kait_os_main.services.tools.allowed_tools_reconciler import (
            normalize_allowed_tool_names,
            reconcile_processor_allowed_tools,
        )

        async def _bind_once() -> dict[str, Any]:
            async with _processor_binding_guard(
                processor_id,
                context=context,
                db_session=db,
                action="bind",
            ):
                processor = await _select_processor_unit(
                    db=db,
                    processor_id=processor_id,
                    user_id=caller_user_id,
                    for_update=True,
                )
                if not processor:
                    return {"error": "ProcessorUnit not found or not authorized", "error_code": TS_BIND_FAILED}

                reconcile = await reconcile_processor_allowed_tools(
                    db=db,
                    processor=processor,
                    user_id=caller_user_id,
                    include_native_tools=False,
                    skip_availability_scan=True,
                )
                current_tools = reconcile["valid_tools"]
                if reconcile["removed_tools"]:
                    logger.warning(
                        "[Toolsmith] Processor %s stale bindings pruned before bind: %s",
                        processor_id,
                        reconcile["removed_tools"],
                    )

                if resolved_tool_name in current_tools:
                    if reconcile["changed"]:
                        await db.commit()
                    return toolsmith_noop_envelope(
                        message="Tool already bound",
                        data={
                            "tool_name": resolved_tool_name,
                            "resolved_tool_name": resolved_tool_name,
                            "requested_tool_name": tool_name,
                            "processor_id": str(processor_id),
                            "bound_tools": current_tools,
                            "already_bound": True,
                            "result_code": "ALREADY_BOUND",
                        },
                    )

                new_tools = normalize_allowed_tool_names([*current_tools, resolved_tool_name])
                await _persist_allowed_tools(db=db, processor=processor, allowed_tools=new_tools)
                await db.commit()
                from kait_os_main.core.common.observability.cache_events import binding

                binding("bind", processor_id)
                return {
                    "tool_name": resolved_tool_name,
                    "resolved_tool_name": resolved_tool_name,
                    "requested_tool_name": tool_name,
                    "processor_id": str(processor_id),
                    "bound_tools": new_tools,
                    "message": f"Tool '{resolved_tool_name}' bound successfully",
                    "already_bound": False,
                }

        result_payload = await _run_binding_operation_with_retry(
            db=db,
            operation_name="bind_tool_to_processor",
            runner=_bind_once,
        )
        if isinstance(result_payload, dict) and "success" in result_payload:
            return result_payload

        from kait_os_main.tools.tool_context import get_current_processor

        current_processor = get_current_processor()
        if current_processor and hasattr(current_processor, "allowed_tools"):
            allowed_tools = list(current_processor.allowed_tools or [])
            current_processor.allowed_tools = normalize_allowed_tool_names([*allowed_tools, resolved_tool_name])

        return result_payload
    except Exception as exc:
        logger.error(
            "[Toolsmith] Failed to bind tool '%s' to processor '%s': %s",
            tool_name,
            processor_id,
            exc,
            exc_info=True,
        )
        return {"error": "Failed to bind tool due to internal error", "error_code": TS_BIND_FAILED}


@toolsmith_public_handler(default_error_code=TS_BIND_FAILED)
async def unbind_tool_from_processor(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    tool_name = str(params.get("tool_name", "")).strip()
    if not tool_name:
        return {"error": "tool_name is required", "error_code": TS_VALIDATION_FAILED}
    resolved_tool_name = canonicalize_tool_name(tool_name)

    context = get_context_with_fallback(context)
    config, policy_error = await enforce_tool_manager_action_policy(
        action="unbind",
        params=params,
        context=context,
        tool_name="unbind_tool_from_processor",
    )
    if policy_error is not None:
        return policy_error
    category_error = await _validate_binding_target_category_policy(
        tool_name=tool_name,
        context=context,
        config=config,
    )
    if category_error is not None:
        return category_error

    db = context.get("db")
    if not db:
        return {"error": "Database session not available", "error_code": TS_DB_UNAVAILABLE}

    caller_user_id = _resolve_caller_user_id(context)
    if caller_user_id is None:
        return {"error": "Valid user_id context is required", "error_code": TS_VALIDATION_FAILED}
    context = {**context, "user_id": str(caller_user_id)}

    processor_id = _resolve_processor_id(params, context)
    if not processor_id:
        return {"error": "processor_id not available. Omit processor_id to use the current processor/self when available.", "error_code": TS_BIND_FAILED}

    if isinstance(processor_id, str):
        try:
            processor_id = UUID(processor_id)
        except ValueError:
            return {"error": f"Invalid processor_id format: {processor_id}", "error_code": TS_VALIDATION_FAILED}

    resolved_system_tool_name = _try_resolve_system_tool_name_fast(tool_name)
    resolved_known_tool_name = resolved_system_tool_name
    if not resolved_known_tool_name:
        from .discovery import get_tool_info

        info_env = await get_tool_info(
            {
                "tool_name": tool_name,
                "skip_usability": True,
                "connector_id": params.get("connector_id") or params.get("server_id") or params.get("serverId"),
            },
            _policy_enforced_context(context),
        )
        info_ok, info_data, info_error_code, info_error_message = unwrap_toolsmith_data(info_env)
        if not info_ok or not isinstance(info_data, dict):
            return {
                "error": info_error_message or f"Tool '{tool_name}' not found",
                "error_code": info_error_code or TS_TOOL_NOT_FOUND,
            }
        resolved_known_tool_name = canonicalize_tool_name(str(info_data.get("name") or tool_name).strip())
        if not resolved_known_tool_name:
            resolved_known_tool_name = resolved_tool_name

    try:
        from kait_os_main.services.tools.allowed_tools_reconciler import reconcile_processor_allowed_tools

        async def _unbind_once() -> dict[str, Any]:
            async with _processor_binding_guard(
                processor_id,
                context=context,
                db_session=db,
                action="unbind",
            ):
                processor = await _select_processor_unit(
                    db=db,
                    processor_id=processor_id,
                    user_id=caller_user_id,
                    for_update=True,
                )
                if not processor:
                    return {"error": "ProcessorUnit not found or not authorized", "error_code": TS_BIND_FAILED}

                reconcile = await reconcile_processor_allowed_tools(
                    db=db,
                    processor=processor,
                    user_id=caller_user_id,
                    include_native_tools=False,
                    skip_availability_scan=True,
                )
                current_tools = reconcile["valid_tools"]
                if reconcile["removed_tools"]:
                    logger.warning(
                        "[Toolsmith] Processor %s stale bindings pruned before unbind: %s",
                        processor_id,
                        reconcile["removed_tools"],
                    )

                if resolved_known_tool_name not in current_tools:
                    if reconcile["changed"]:
                        await db.commit()
                    return toolsmith_noop_envelope(
                        message=f"Tool '{resolved_known_tool_name}' is not currently bound to this processor",
                        data={
                            "tool_name": resolved_known_tool_name,
                            "resolved_tool_name": resolved_known_tool_name,
                            "requested_tool_name": tool_name,
                            "processor_id": str(processor_id),
                            "bound_tools": current_tools,
                            "already_unbound": True,
                            "result_code": "ALREADY_UNBOUND",
                        },
                    )

                new_tools = [name for name in current_tools if name != resolved_known_tool_name]
                await _persist_allowed_tools(db=db, processor=processor, allowed_tools=new_tools)
                await db.commit()
                from kait_os_main.core.common.observability.cache_events import binding

                binding("unbind", processor_id)
                return {
                    "tool_name": resolved_known_tool_name,
                    "resolved_tool_name": resolved_known_tool_name,
                    "requested_tool_name": tool_name,
                    "processor_id": str(processor_id),
                    "bound_tools": new_tools,
                    "message": f"Tool '{resolved_known_tool_name}' unbound successfully",
                    "already_unbound": False,
                }

        result_payload = await _run_binding_operation_with_retry(
            db=db,
            operation_name="unbind_tool_from_processor",
            runner=_unbind_once,
        )
        if isinstance(result_payload, dict) and "success" in result_payload:
            return result_payload

        from kait_os_main.tools.tool_context import get_current_processor

        current_processor = get_current_processor()
        if current_processor and hasattr(current_processor, "allowed_tools"):
            allowed_tools = list(current_processor.allowed_tools or [])
            if resolved_known_tool_name in allowed_tools:
                current_processor.allowed_tools = [name for name in allowed_tools if name != resolved_known_tool_name]

        return result_payload
    except Exception as exc:
        logger.error(
            "[Toolsmith] Failed to unbind tool '%s' from processor '%s': %s",
            tool_name,
            processor_id,
            exc,
            exc_info=True,
        )
        return {"error": "Failed to unbind tool due to internal error", "error_code": TS_BIND_FAILED}


@toolsmith_public_handler(default_error_code=TS_BIND_FAILED)
async def get_processor_tools(params: dict[str, Any], context: dict[str, Any] = None) -> dict[str, Any]:
    params = dict(params or {})
    context = get_context_with_fallback(context)
    _config, policy_error = await enforce_tool_manager_action_policy(
        action="processor_tools",
        params=params,
        context=context,
        tool_name="get_processor_tools",
    )
    if policy_error is not None:
        return policy_error

    include_info = bool(params.get("include_info", False))
    requested_profile = str(params.get("profile", "")).strip().lower()
    advanced_mode = bool(params.get("advanced_mode", False))

    db = context.get("db")
    if not db:
        return {"error": "Database session not available", "error_code": TS_DB_UNAVAILABLE}

    caller_user_id = _resolve_caller_user_id(context)
    if caller_user_id is None:
        return {"error": "Valid user_id context is required", "error_code": TS_VALIDATION_FAILED}
    context = {**context, "user_id": str(caller_user_id)}

    processor_id = _resolve_processor_id(params, context)
    if not processor_id:
        return {"error": "processor_id not available. Omit processor_id to use the current processor/self when available.", "error_code": TS_BIND_FAILED}

    if isinstance(processor_id, str):
        try:
            processor_id = UUID(processor_id)
        except ValueError:
            return {"error": f"Invalid processor_id: {processor_id}", "error_code": TS_VALIDATION_FAILED}

    try:
        from kait_os_main.services.tools.allowed_tools_reconciler import reconcile_processor_allowed_tools

        async def _get_tools_once() -> tuple[Any | None, list[str], dict[str, Any]]:
            async with _processor_binding_guard(
                processor_id,
                context=context,
                db_session=db,
                action="processor_tools",
            ):
                processor = await _select_processor_unit(
                    db=db,
                    processor_id=processor_id,
                    user_id=caller_user_id,
                    for_update=False,
                )
                if not processor:
                    return None, [], {}

                reconcile = await reconcile_processor_allowed_tools(
                    db=db,
                    processor=processor,
                    user_id=caller_user_id,
                    commit=False,
                    apply_changes=False,
                )
                tool_names = reconcile["valid_tools"]
                if reconcile["removed_tools"]:
                    logger.warning(
                        "[Toolsmith] Processor %s stale bindings detected on read (not persisted): %s",
                        processor_id,
                        reconcile["removed_tools"],
                    )
                return processor, tool_names, reconcile

        processor, tool_names, reconcile = await _run_binding_operation_with_retry(
            db=db,
            operation_name="get_processor_tools",
            runner=_get_tools_once,
        )
        if not processor:
            return _merge_hint(
                {"error": "ProcessorUnit not found or not authorized", "error_code": TS_BIND_FAILED},
                _resolve_processor_hint_message(params, context),
            )

        visibility = _resolve_visibility(
            tool_names=tool_names,
            requested_profile=requested_profile,
            advanced_mode=advanced_mode,
        )
        visible_names = list(visibility.get("visible_names", []))
        hidden_names = list(visibility.get("hidden_names", []))
        visible_name_set = set(visible_names)
        if not include_info:
            return _build_processor_tools_response(
                processor_id=processor_id,
                processor_name=processor.name,
                tools=tool_names,
                visible_tools=visible_names,
                hidden_tools=hidden_names,
                visibility=visibility,
                reconciliation={
                    "changed": bool(reconcile.get("changed", False)),
                    "removed_tools": list(reconcile.get("removed_tools", [])),
                    "persisted": False,
                },
            )

        from .discovery import get_tool_info

        tools_with_info = []
        for name in tool_names:
            info_env = await get_tool_info({"tool_name": name}, _policy_enforced_context(context))
            ok, info_data, _error_code, error_message = unwrap_toolsmith_data(info_env)
            if ok and isinstance(info_data, dict):
                tools_with_info.append(
                    {
                        "name": name,
                        "description": info_data.get("description", ""),
                        "category": info_data.get("category", ""),
                        "provider_type": info_data.get("provider_type", "native"),
                    }
                )
            else:
                tools_with_info.append(
                    {
                        "name": name,
                        "description": "Info not available",
                        "error": error_message or "Unknown",
                    }
                )

        visible_tools_with_info = [tool for tool in tools_with_info if str(tool.get("name", "")) in visible_name_set]
        return _build_processor_tools_response(
            processor_id=processor_id,
            processor_name=processor.name,
            tools=tools_with_info,
            visible_tools=visible_tools_with_info,
            hidden_tools=hidden_names,
            visibility=visibility,
            reconciliation={
                "changed": bool(reconcile.get("changed", False)),
                "removed_tools": list(reconcile.get("removed_tools", [])),
                "persisted": False,
            },
        )
    except Exception as exc:
        logger.error(f"[Toolsmith] Failed to get processor tools: {exc}", exc_info=True)
        return {"error": "Failed to get processor tools due to internal error", "error_code": TS_BIND_FAILED}


__all__ = ["bind_tool_to_processor", "unbind_tool_from_processor", "get_processor_tools"]
