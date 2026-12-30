"""Input-adjacent projection of one AI's active work across sessions."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from kait_os_main.core.context.filters.base import BaseContextFilter
from kait_os_main.core.runtime.service_ports import project_ai_active_work_index
from kait_os_main.schemas.context import ContextPart


class AIActiveWorkIndexFilter(BaseContextFilter):
    """Return a bounded read-only active-work index as one late-context part."""

    filter_type = "ai_active_work_index"
    requires_database = True

    async def apply(
        self,
        db_session: AsyncSession,
        pipeline_state: dict[str, Any],
        user_id: UUID | str | None = None,
        session_id: UUID | str | None = None,
        ai_instance_id: UUID | str | None = None,
        config: dict[str, Any] | None = None,
    ) -> list[ContextPart]:
        if db_session is None or not hasattr(db_session, "execute"):
            raise ValueError("AIActiveWorkIndexFilter requires an executable database session")

        execution_id = pipeline_state.get("execution_id") if isinstance(pipeline_state, dict) else None
        projection = await project_ai_active_work_index(
            db_session,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
            current_session_id=session_id,
            current_execution_id=execution_id,
            config=config,
        )
        if projection is None:
            return []

        return [
            ContextPart(
                type="late_context",
                content=str(projection["content"]),
                metadata={
                    "source_filter": self.filter_type,
                    "schema": "kait.ai_active_work_index.v1",
                    "session_count": int(projection["session_count"]),
                    "truncated": bool(projection["truncated"]),
                    "read_only": True,
                },
            )
        ]


__all__ = ["AIActiveWorkIndexFilter"]
