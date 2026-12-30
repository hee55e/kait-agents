"""Dynamic native handler for the single public ``computer_use`` tool."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

from kait_os_main.contracts.computer_use.actions import COMPUTER_USE_STOP_ACTION_NAMES
from kait_os_main.services.computer_use.authority import (
    COMPUTER_USE_POLICY_CONTEXT_KEY,
    DesktopComputerUseAuthority,
)
from kait_os_main.services.system.config_provider import load_computer_use_config
from kait_os_main.services.computer_use import read_timing

logger = logging.getLogger(__name__)

# Public projection only. Native identity/raw actuator arguments are not output fields.
_PUBLIC_RESULT_FIELDS = frozenset({
    "ok", "status", "action", "summary", "execution_surface", "session", "apps",
    "windows", "target", "observation", "driver", "verification", "audit_id",
    "output_segments", "error", "dispatch_state", "input_state", "observation_state",
    "effect_state", "steps", "sequence_results", "cursor_position", "capture_path",
    "asset_ref", "coordinate_frame", "uia_status",
    # status / request_access: access mode, grants, host lease, capabilities.
    "access", "code_result", "screen_frame", "basis_frame_id",
})

_authority: DesktopComputerUseAuthority | None = None


def _get_authority() -> DesktopComputerUseAuthority:
    global _authority
    if _authority is None:
        _authority = DesktopComputerUseAuthority()
    return _authority


@read_timing.trace_read_call
async def computer_use(
    action: str,
    *,
    _context: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Execute through authority; transport ACKs do not establish app success.

    Registered owners retain active sessions across handler reloads. End an owned
    session before validating a newly deployed adapter/authority generation.
    Exact UIA scroll targets use element_ref with scroll_by=page, never mixed
    with screen coordinates; the pinned backend increments whole pages. Unsafe
    unbound foreground wheel fallback is rejected before dispatch.
    """

    payload = {"action": action, **kwargs}
    if action in {"run", "reset"}:
        from kait_os_main.contracts.computer_use.validation import validate_request
        from kait_os_main.contracts.computer_use.errors import ComputerUseContractError

        try:
            request = validate_request(action, kwargs)
        except ComputerUseContractError as exc:
            return {"ok": False, "status": "failed", "action": action, "error": exc.to_error()}
        from kait_os_main.services.computer_use import code_runtime
        from .code_dispatch import build_dispatch_action

        entrypoint = getattr(code_runtime, action, None)
        if not callable(entrypoint):
            return {
                "ok": False, "status": "error", "action": action,
                "error": {"code": "backend_unavailable", "retryable": False,
                          "message": "The code-first runtime entrypoint is not integrated in this backend generation.",
                          "details": {"input_replay_safe": False}},
            }
        # The script orchestrator never enters DesktopComputerUseAuthority or
        # holds its user lock. Each SDK operation re-enters the ordinary gate.
        trusted_context = dict(_context or {})
        if action == "run":
            result = await entrypoint(
                request.code, context=trusted_context,
                dispatch_action=build_dispatch_action(trusted_context),
                timeout_ms=request.timeout_ms,
            )
        else:
            result = await entrypoint(context=trusted_context)
        return {key: value for key, value in result.items() if key in _PUBLIC_RESULT_FIELDS}
    # Desktop authority consumes only these authenticated identities. The
    # generic handler context can contain live DB/session handles; forwarding
    # it wholesale fails signed owner RPC and leaks unrelated runtime state.
    context = {
        key: value for key in ("user_id", "session_id", "ai_instance_id")
        if isinstance(_context, Mapping) and isinstance(value := _context.get(key), str)
    }
    if action == "workspace":
        from kait_os_main.services.computer_use.workspace import execute_workspace

        return await execute_workspace(kwargs, context=context)
    if str(action or "").strip().lower() not in COMPUTER_USE_STOP_ACTION_NAMES:
        # A stop never waits on the policy store. Every other action gets the
        # same loader, precedence and context key as the shared Tool Gate, read
        # once per call; the authority enforces only this snapshot. A user DB
        # session that is present but unusable is "unavailable", never a reason
        # to fall back to process env or typed defaults.
        try:
            with read_timing.read_stage("policy_load"):
                policy_config = await load_computer_use_config(
                    dict(_context or {}),
                    require_usable_user_store=True,
                )
        except Exception as exc:
            # No snapshot: the authority refuses the action (policy_unavailable).
            logger.warning("Computer Use policy snapshot unavailable: %s", type(exc).__name__)
        else:
            context[COMPUTER_USE_POLICY_CONTEXT_KEY] = asdict(policy_config)
    with read_timing.read_stage("authority"):
        result = await _get_authority().execute(payload, context=context)
    result = await _name_busy_holder(result, _context)
    query = str(kwargs.get("query") or "").casefold()
    observation = result.get("observation")
    if query and isinstance(observation, dict):
        # Public projection only: keep full snapshot authority inside the runtime.
        elements = observation.get("elements", [])
        matches = [
            item for item in elements
            if query in str(item.get("label", "")).casefold()
            or query in str(item.get("value", "")).casefold()
        ]
        result = {
            **result,
            "observation": {
                **observation, "elements": matches, "element_count": len(matches),
                "total_element_count": len(elements), "query": query,
                "tree_markdown": "",
                "tree_truncated": bool(observation.get("tree_markdown")) or bool(observation.get("tree_truncated")),
            },
        }
    elif (action not in {"observe", "zoom"} and isinstance(observation, dict)
          and (observation.get("elements") or observation.get("tree_markdown"))):
        # Automatic post-action feedback is pixel-first. Full AX stays in the
        # authority for protected-element checks; explicit observe retrieves it.
        result = {
            **result,
            "summary": str(result.get("summary") or "")[:1900] + " Accessibility details omitted; use observe(query=...) for controls.",
            "observation": {
                **observation, "elements": [], "element_count": 0,
                "total_element_count": len(observation.get("elements", [])),
                "tree_markdown": "",
                "tree_truncated": bool(observation.get("tree_markdown")) or bool(observation.get("tree_truncated")),
            },
        }
    return {key: value for key, value in result.items() if key in _PUBLIC_RESULT_FIELDS}


async def _name_busy_holder(result: dict[str, object], _context: Mapping[str, object] | None) -> dict[str, object]:
    """computer_busy for the same user: name the AI that holds the host.

    The authority only knows the holder's AI instance id; its display name
    comes from this user's own AI instances (the handler's DB session). Best
    effort: without a name the id stays.
    """
    error = result.get("error")
    details = error.get("details") if isinstance(error, dict) else None
    holder = details.get("holder") if isinstance(details, dict) else None
    if not (
        isinstance(error, dict)
        and error.get("code") == "computer_busy"
        and isinstance(holder, dict)
        and holder.get("same_user") is True
        and isinstance(holder.get("ai_instance_id"), str)
        and isinstance(_context, Mapping)
    ):
        return result
    db = _context.get("db")
    user_id = _context.get("user_id")
    if db is None or not user_id:
        return result
    try:
        from uuid import UUID

        from kait_os_main.crud.ai.crud_cognitive_architecture import get_ai_instance

        instance = await get_ai_instance(db, UUID(str(holder["ai_instance_id"])), user_id=UUID(str(user_id)))
        name = str(getattr(instance, "name", "") or "").strip()
    except Exception:
        logger.debug("Computer Use busy holder name unavailable", exc_info=True)
        return result
    if not name:
        return result
    named = {key: value for key, value in holder.items() if key != "ai_instance_id"}
    named["ai_name"] = name[:200]
    return {**result, "error": {**error, "details": {**details, "holder": named}}}


def _set_authority_for_tests(
    authority: DesktopComputerUseAuthority | None,
) -> None:
    global _authority
    _authority = authority


__all__ = ["computer_use"]
