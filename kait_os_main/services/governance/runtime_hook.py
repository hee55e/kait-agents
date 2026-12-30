from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.services.governance.policy_resolver import resolve_supervisor_assignment


@dataclass(frozen=True)
class PostTurnGovernanceHookResult:
    scheduled: bool
    reason: str
    metadata: dict[str, Any]


async def maybe_schedule_post_turn_governance(
    db: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    target_ai_instance_id: UUID,
    reviewed_turn_id: str | None = None,
    reviewed_execution_id: UUID | None = None,
    terminal_status: str = "completed",
    source: str = "manual_probe",
    request_metadata: dict[str, Any] | None = None,
    persistence_completed: bool = True,
) -> PostTurnGovernanceHookResult:
    """Safe Phase-1 post-turn hook probe.

    This function intentionally does not call supervisor AI and does not create a
    synthetic turn yet. It only proves the owner boundary and assignment lookup
    are safe before runtime hook integration.
    """

    if not persistence_completed:
        return PostTurnGovernanceHookResult(False, "persistence_not_completed", {"source": source})

    metadata = request_metadata if isinstance(request_metadata, dict) else {}
    if str(metadata.get("source") or "").strip().lower() == "session_supervision" or isinstance(
        metadata.get("supervision"), dict
    ):
        return PostTurnGovernanceHookResult(False, "supervision_generated_turn_skipped", {"source": source})

    normalized_status = str(terminal_status or "").strip().lower()
    if normalized_status in {"interrupted", "failed", "timeout", "error"}:
        return PostTurnGovernanceHookResult(False, "terminal_status_skipped", {"terminal_status": normalized_status})

    assignment = await resolve_supervisor_assignment(
        db,
        user_id=user_id,
        session_id=session_id,
        target_ai_instance_id=target_ai_instance_id,
    )
    if assignment is None:
        return PostTurnGovernanceHookResult(False, "no_assignment", {"source": source})

    return PostTurnGovernanceHookResult(
        True,
        "assignment_resolved",
        {
            "assignment_id": str(assignment.assignment_id),
            "reviewed_turn_id": reviewed_turn_id,
            "reviewed_execution_id": str(reviewed_execution_id) if reviewed_execution_id else None,
            "source": source,
        },
    )
