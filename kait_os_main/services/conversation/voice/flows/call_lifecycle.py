"""Call lifecycle responsibilities shared by every voice transport.

A live call has two obligations that are not about moving audio:

* what was said must survive the hang-up, and
* what the call cost must be measurable afterwards.

Both are transport-independent, so they live here rather than inside the
realtime flow.  A SIP call, a WebRTC call and a websocket call all need the same
two behaviours, and duplicating them per transport is how one of them silently
ends up without a transcript.

Persistence reuses the existing conversation owner.  A second write path would
let ordering and duplication diverge from ordinary chat messages, and a call
turn is not a different kind of message — only a different way of arriving.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from kait_os_main.core.common.observability.voice import (
    emit_voice_observation,
    get_voice_observation_context,
    voice_observation_scope,
)

from ..runtime.call_cost import CallCostMeter

logger = logging.getLogger(__name__)


class VoiceCallLifecycleMixin:
    """Owns call turn persistence and cost reporting for a voice transport."""

    def _build_call_turn_persister(
        self,
        *,
        session_id: str,
        ai_instance_id: str,
    ) -> Callable[[str, str], Awaitable[None]]:
        """Build the callback that writes one call turn to the session transcript.

        The realtime path projects transcript events to a connected surface, but
        a phone call has no surface at all.  This callback is what lets the call
        survive the hang-up.
        """

        async def _persist(user_text: str, assistant_text: str) -> None:
            from kait_os_main.services.conversation.message_persistence import (
                MessagePersistenceService,
            )

            try:
                session_uuid = UUID(str(session_id))
                ai_uuid = UUID(str(ai_instance_id)) if ai_instance_id else None
            except (TypeError, ValueError):
                logger.warning("call turn not persisted: unusable session identity")
                return

            async def _write(db: Any) -> None:
                service = MessagePersistenceService(db, self.user_id)
                if user_text:
                    await service.save_user_message(
                        session_id=session_uuid,
                        ai_instance_id=ai_uuid,
                        content=user_text,
                        input_type="voice",
                        metadata={"transport": "realtime_voice"},
                    )
                if assistant_text:
                    await service.save_ai_message(
                        session_id=session_uuid,
                        ai_instance_id=ai_uuid,
                        content=assistant_text,
                        metadata={"transport": "realtime_voice"},
                    )

            if self.db is not None:
                await _write(self.db)
                # The message owner flushes and leaves the commit to its caller,
                # so a call turn that is not committed here is rolled back when
                # the call's session closes.  That is exactly the case this
                # callback exists for: a hang-up must not erase the transcript.
                await self.db.commit()
                return
            async with self._require_unit_of_work().open(
                "voice.call_turn_persist"
            ) as scoped_db:
                await _write(scoped_db)

        return _persist

    @staticmethod
    def _emit_call_cost(
        cost_meter: CallCostMeter,
        *,
        session_id: str | None = None,
        turn_id: str | None = None,
        transport: str = "realtime",
    ) -> bool:
        """Report what the call cost, marking unmeasured usage as unmeasured.

        ``emit_voice_observation`` writes through the current request context and
        silently returns ``False`` when none is bound.  A call that arrives over
        SIP has no inbound HTTP request behind it, so relying on an ambient
        context would drop the cost report of exactly the calls this exists for.
        Bind one here when it is missing.
        """

        cost_report = cost_meter.report()
        tokens = cost_report.get("tokens") or {}
        fields = {
            "duration_ms": cost_report["duration_ms"],
            "total_cost": cost_report["total_cost"],
            "cost_per_minute": cost_report["cost_per_minute"],
            "usage_measured": cost_report["usage_measured"],
            "usage_reports": cost_report["usage_reports"],
            "rates_verified": cost_report["rates_verified"],
            "audio_input_tokens": tokens.get("audio_input"),
            "audio_output_tokens": tokens.get("audio_output"),
        }
        if get_voice_observation_context() is not None:
            return emit_voice_observation("voice.call.cost", **fields)

        with voice_observation_scope(
            session_id=session_id,
            turn_id=turn_id,
            transport=transport,
        ):
            emitted = emit_voice_observation("voice.call.cost", **fields)
        if not emitted:  # pragma: no cover - scope binding is deterministic
            logger.warning(
                "voice.call.cost could not be emitted; total_cost=%s usage_measured=%s",
                cost_report["total_cost"],
                cost_report["usage_measured"],
            )
        return emitted


__all__ = ["VoiceCallLifecycleMixin"]
