from __future__ import annotations

from typing import Any
from uuid import UUID

from kait_os_main.services.governance.contracts import build_inject_turn_effect_envelope, build_inject_turn_metadata


def build_supervisor_inject_turn_effect(
    *,
    policy_id: UUID | str,
    decision_id: UUID | str,
    session_id: UUID | str,
    supervisor_ai_id: UUID | str,
    target_ai_id: UUID | str,
    cycle_index: int,
    message: Any,
    reviewed_turn_id: str | None = None,
    reviewed_execution_id: UUID | str | None = None,
    supervisor_name: str | None = None,
) -> dict[str, Any]:
    metadata = build_inject_turn_metadata(
        policy_id=policy_id,
        decision_id=decision_id,
        supervisor_ai_id=supervisor_ai_id,
        target_ai_id=target_ai_id,
        cycle_index=cycle_index,
        reviewed_turn_id=reviewed_turn_id,
        reviewed_execution_id=reviewed_execution_id,
        supervisor_name=supervisor_name,
    )
    return build_inject_turn_effect_envelope(
        decision_id=decision_id,
        session_id=session_id,
        target_ai_id=target_ai_id,
        message=message,
        metadata=metadata,
    )
