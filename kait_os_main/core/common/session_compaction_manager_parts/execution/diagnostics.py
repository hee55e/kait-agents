"""Auto-compaction diagnostics: last-decision receipt and skip/applied logging."""

# quality-gate: allow-any because=pure relocation from core/common/session_compaction_manager.py (2026-09-03); the compaction payload boundary is untyped upstream

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)


class AutoCompactionDiagnosticsMixin:
    def get_last_auto_compaction_diagnostic(self) -> dict[str, Any]:
        return dict(self._last_auto_compaction_diagnostic)

    def _active_summary_refresh_stopped(self) -> bool:
        return self._last_auto_compaction_diagnostic.get("reason") in {
            "active_summary_refresh_no_tail",
            "active_summary_refresh_open_tool_turn",
        }

    def _set_auto_compaction_diagnostic(
        self,
        *,
        status: str,
        reason: str,
        session_id: UUID | None,
        ai_instance_id: UUID | None,
        compaction_gate: str,
        trigger_reason: str | None,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": status,
            "session": str(session_id) if session_id is not None else None,
            "ai_instance": str(ai_instance_id) if ai_instance_id is not None else None,
            "gate": str(compaction_gate or "").strip().lower() or "overflow",
            "trigger": trigger_reason or "unspecified",
            "reason": reason,
        }
        if isinstance(details, dict):
            payload.update({key: value for key, value in details.items() if value is not None})
        self._last_auto_compaction_diagnostic = dict(payload)
        return payload

    def _log_auto_compaction_skip(
        self,
        *,
        reason: str,
        session_id: UUID | None,
        ai_instance_id: UUID | None,
        compaction_gate: str,
        trigger_reason: str | None,
        details: dict[str, Any] | None = None,
    ) -> None:
        payload = self._set_auto_compaction_diagnostic(
            status="skipped",
            reason=reason,
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            compaction_gate=compaction_gate,
            trigger_reason=trigger_reason,
            details=details,
        )
        logger.info("[SessionCompaction] Auto compact skipped: %s", payload)

    def _log_auto_compaction_applied(
        self,
        *,
        session_id: UUID | None,
        ai_instance_id: UUID | None,
        compaction_gate: str,
        trigger_reason: str | None,
        details: dict[str, Any] | None = None,
    ) -> None:
        payload = self._set_auto_compaction_diagnostic(
            status="applied",
            reason="applied",
            session_id=session_id,
            ai_instance_id=ai_instance_id,
            compaction_gate=compaction_gate,
            trigger_reason=trigger_reason,
            details=details,
        )
        logger.info("[SessionCompaction] Auto compact applied: %s", payload)
