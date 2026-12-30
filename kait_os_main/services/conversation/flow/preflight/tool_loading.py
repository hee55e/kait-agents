"""Tool loading helpers for ConversationService."""

from __future__ import annotations

from typing import Any
import time

from kait_os_main.core.common.observability import record_performance_budget_probe


def _set_client_secrets(client_secrets: dict[str, Any] | None) -> None:
    from kait_os_main.services.tools.tool_executor_service import set_client_secrets

    set_client_secrets(client_secrets)


def _clear_request_utcp_manuals() -> None:
    from kait_os_main.tools.tool_registry import clear_request_utcp_manuals

    clear_request_utcp_manuals()


def _clear_request_skill_manifests() -> None:
    from kait_os_main.core.skills.request_snapshot import clear_request_skill_manifests

    clear_request_skill_manifests()


def capture_request_skill_filter_params() -> dict[str, Any]:
    """Copy the preflight Skill snapshot into graph/runtime filter params.

    ContextVars do not reliably cross worker/task boundaries. The graph
    pipeline_state is the explicit owner for ContextBuilder inputs, so the
    Skill catalog snapshot exposed to the model must ride that path.
    """
    from kait_os_main.core.skills.request_snapshot import build_request_skill_filter_params

    return build_request_skill_filter_params()


def capture_request_utcp_manual_filter_params() -> dict[str, Any]:
    """Copy request-scoped UTCP manuals into graph/runtime filter params.

    This handoff is intentionally empty unless request-local manuals already
    exist, for example custom tools or a later requested-name lazy seed. It must
    not trigger a full user-tool catalog materialization from conversation
    preflight.
    """
    from kait_os_main.tools.tool_registry import build_request_utcp_manual_filter_params

    return build_request_utcp_manual_filter_params()


async def _merge_user_skill_manifests(
    *,
    db: Any,
    user_id: Any,
    request_metadata: dict[str, Any] | None = None,
    skill_snapshot_required: bool = True,
    allowed_skill_names: list[str] | None = None,
) -> int:
    from kait_os_main.core.skills.request_snapshot import merge_user_skill_manifests

    return await merge_user_skill_manifests(
        db=db,
        user_id=user_id,
        include_body=False,
        request_metadata=request_metadata,
        required=skill_snapshot_required,
        allowed_skill_names=allowed_skill_names,
    )


async def _merge_user_utcp_manuals(*, db: Any, user_id: Any, ai_instance_id: Any) -> int:
    from kait_os_main.tools.tool_registry import merge_user_utcp_manuals

    return await merge_user_utcp_manuals(
        db=db,
        user_id=user_id,
        ai_instance_id=ai_instance_id,
    )


def _set_request_custom_tools(custom_tools: list[dict[str, Any]]) -> None:
    from kait_os_main.tools.tool_registry import set_request_custom_tools

    set_request_custom_tools(custom_tools)


def set_client_secrets_or_raise(*, client_secrets: dict[str, Any] | None, log: Any) -> None:
    try:
        _set_client_secrets(client_secrets)
    except Exception as exc:
        log.exception("[ConversationService] Failed to set client secrets")
        raise RuntimeError("Failed to set client secrets") from exc


def clear_request_manuals_snapshot() -> None:
    # 이전 턴/요청의 manual 잔존 방지 (요청 단위 스냅샷으로 재구성)
    _clear_request_utcp_manuals()
    _clear_request_skill_manifests()


async def merge_user_skills_or_raise(
    *,
    db: Any,
    user_id: Any,
    log: Any,
    request_metadata: dict[str, Any] | None = None,
    skill_snapshot_required: bool = True,
    allowed_skill_names: list[str] | None = None,
) -> int:
    start = time.perf_counter()
    try:
        return await _merge_user_skill_manifests(
            db=db,
            user_id=user_id,
            request_metadata=request_metadata,
            skill_snapshot_required=skill_snapshot_required,
            allowed_skill_names=allowed_skill_names,
        )
    except Exception as exc:
        log.exception("[ConversationService] Failed to load user skills")
        raise RuntimeError("Failed to load user skills") from exc
    finally:
        record_performance_budget_probe(
            log,
            budget_name="skill_preflight",
            duration_ms=(time.perf_counter() - start) * 1000,
            extra_fields={
                "skill_preflight_include_body": False,
                "skill_preflight_required": bool(skill_snapshot_required),
                "skill_preflight_skipped": not bool(skill_snapshot_required),
                "skill_preflight_allowed_skill_count": (
                    len(allowed_skill_names) if isinstance(allowed_skill_names, list) else None
                ),
            },
        )


async def merge_user_tools_or_raise(
    *,
    db: Any,
    user_id: Any,
    ai_instance_id: Any,
    log: Any,
) -> int:
    try:
        return await _merge_user_utcp_manuals(
            db=db,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
        )
    except Exception as exc:
        log.exception("[ConversationService] Failed to load user tools")
        raise RuntimeError("Failed to load user tools") from exc


def inject_custom_tools_or_raise(*, custom_tools: list[dict[str, Any]], log: Any) -> None:
    try:
        _set_request_custom_tools(custom_tools)
    except Exception as exc:
        log.exception("[ConversationService] Failed to inject custom tools")
        raise RuntimeError("Failed to load custom tools") from exc
