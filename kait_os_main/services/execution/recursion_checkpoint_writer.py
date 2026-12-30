"""Recursion checkpoint payload/writer compatibility layer.

Workbench 및 레거시 계약에서 요구하는 Recursion checkpoint API를 유지한다.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from kait_os_main.core.common.checkpoints import get_recursion_checkpoint_store
from kait_os_main.core.common.enums import RecursionCheckpointPhase
from kait_os_main.utils.json_utils import to_json_compatible

logger = logging.getLogger(__name__)


class RecursionCheckpointWriter:
    """Recursion 상태를 checkpoint store에 비차단으로 기록한다."""

    _DEFAULT_TIMEOUT_SECONDS = 0.25

    def __init__(
        self,
        *,
        db: Any = None,
        session_id: Any = None,
        ai_instance_id: Any = None,
        user_id: Any = None,
        enabled: bool = False,
        kind: str | None = None,
        write_timeout_seconds: float | None = None,
    ) -> None:
        self.db = db
        self.session_id = str(session_id) if session_id is not None else None
        self.ai_instance_id = str(ai_instance_id) if ai_instance_id is not None else None
        self.user_id = str(user_id) if user_id is not None else None
        self.enabled = bool(enabled)
        self.kind = kind
        self.write_timeout_seconds = (
            float(write_timeout_seconds)
            if isinstance(write_timeout_seconds, (int, float)) and write_timeout_seconds > 0
            else self._DEFAULT_TIMEOUT_SECONDS
        )

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(UTC).isoformat()

    @classmethod
    def _normalize_json_safe(cls, value: Any) -> Any:
        def _normalize(value: Any) -> Any:
            if isinstance(value, bytes):
                try:
                    return value.decode("utf-8")
                except UnicodeDecodeError:
                    return f"base64:{base64.b64encode(value).decode('ascii')}"
            if isinstance(value, Mapping):
                return {str(k): _normalize(v) for k, v in value.items()}
            if isinstance(value, (list, tuple, set)):
                return [_normalize(v) for v in value]
            return value

        return to_json_compatible(_normalize(value), circular_value=None)

    def build_payload(
        self,
        *,
        phase: str | RecursionCheckpointPhase,
        recursion_id: str,
        iteration: int | None = None,
        step: int | None = None,
        total_steps: int | None = None,
        execution_id: str | None = None,
        ai_text: str | None = None,
        text_accumulator: list[str] | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        tool_events: list[dict[str, Any]] | None = None,
        cognitive_segments: list[dict[str, Any]] | None = None,
        response_metadata: dict[str, Any] | None = None,
        segment_context: dict[str, Any] | None = None,
        hitl_info: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
        recursion_state_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        phase_value = phase.value if isinstance(phase, RecursionCheckpointPhase) else str(phase)
        payload: dict[str, Any] = {
            "version": 1,
            "phase": phase_value,
            "recursion_id": recursion_id,
            "iteration": int(iteration or 0),
            "step": int(step or 0),
            "total_steps": int(total_steps or 0),
            "execution_id": execution_id,
            "ai_text": ai_text or "",
            "text_accumulator": self._normalize_json_safe(text_accumulator or []),
            "tool_calls": self._normalize_json_safe(tool_calls or []),
            "tool_events": self._normalize_json_safe(tool_events or []),
            "cognitive_segments": self._normalize_json_safe(cognitive_segments or []),
            "response_metadata": self._normalize_json_safe(response_metadata or {}),
            "segment_context": self._normalize_json_safe(segment_context or {}),
            "hitl": self._normalize_json_safe(hitl_info or {}),
            "created_at": self._now_iso(),
        }
        if recursion_state_payload:
            payload["recursion_state"] = self._normalize_json_safe(recursion_state_payload)
        if extra:
            payload["extra"] = self._normalize_json_safe(extra)
        return payload

    async def write_checkpoint(
        self,
        *,
        phase: str | RecursionCheckpointPhase,
        recursion_state: Any | None = None,
        recursion_id: str | None = None,
        iteration: int | None = None,
        step: int | None = None,
        total_steps: int | None = None,
        execution_id: str | None = None,
        ai_text: str | None = None,
        text_accumulator: list[str] | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        tool_events: list[dict[str, Any]] | None = None,
        cognitive_segments: list[dict[str, Any]] | None = None,
        response_metadata: dict[str, Any] | None = None,
        segment_context: dict[str, Any] | None = None,
        hitl_info: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> str | None:
        if not self.enabled:
            return None

        phase_value = phase.value if isinstance(phase, RecursionCheckpointPhase) else str(phase)
        resolved_recursion_id = recursion_id or getattr(recursion_state, "recursion_id", None) or f"rec_{uuid4().hex[:12]}"
        resolved_iteration = (
            int(iteration)
            if isinstance(iteration, int)
            else int(getattr(recursion_state, "current_iteration", 0) or 0)
        )

        state_payload = None
        if recursion_state is not None and hasattr(recursion_state, "to_dict"):
            try:
                state_payload = recursion_state.to_dict()
            except Exception as exc:
                logger.debug(
                    "[RecursionCheckpointWriter] Failed to serialize recursion_state for checkpoint: %s",
                    exc,
                )

        payload = self.build_payload(
            phase=phase_value,
            recursion_id=resolved_recursion_id,
            iteration=resolved_iteration,
            step=step,
            total_steps=total_steps,
            execution_id=execution_id,
            ai_text=ai_text,
            text_accumulator=text_accumulator,
            tool_calls=tool_calls,
            tool_events=tool_events,
            cognitive_segments=cognitive_segments,
            response_metadata=response_metadata,
            segment_context=segment_context,
            hitl_info=hitl_info,
            extra=extra,
            recursion_state_payload=state_payload,
        )

        occurrence_digest = hashlib.sha256(
            f"{resolved_recursion_id}\x1f{phase_value}".encode("utf-8")
        ).hexdigest()[:32]
        checkpoint_id = f"rcp_{occurrence_digest}"
        metadata = {
            "phase": phase_value,
            "recursion_id": resolved_recursion_id,
            "iteration": resolved_iteration,
            "writer": "recursion_checkpoint_writer",
        }

        store = get_recursion_checkpoint_store(db=self.db, kind=self.kind)
        try:
            await asyncio.wait_for(
                store.save(
                    checkpoint_id=checkpoint_id,
                    session_id=self.session_id,
                    ai_instance_id=self.ai_instance_id,
                    state=payload,
                    user_id=self.user_id,
                    metadata=metadata,
                ),
                timeout=self.write_timeout_seconds,
            )
            return checkpoint_id
        except TimeoutError:
            logger.warning(
                "[RecursionCheckpointWriter] Checkpoint write timed out: phase=%s recursion_id=%s",
                phase_value,
                resolved_recursion_id,
            )
            return None
        except Exception as exc:
            logger.warning(
                "[RecursionCheckpointWriter] Checkpoint write failed: phase=%s recursion_id=%s error=%s",
                phase_value,
                resolved_recursion_id,
                exc,
            )
            return None
