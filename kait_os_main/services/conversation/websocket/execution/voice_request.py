"""Request and payload helpers for websocket voice turns."""

from __future__ import annotations

import json
from typing import Any

from kait_os_main.core.input import normalize_attachments as normalize_request_attachments
from kait_os_main.schemas.conversation import ConversationTurnRequest
from kait_os_main.services.conversation.public_ingress import sanitize_public_request_metadata

from .voice_types import VoiceTurnContext


class WebSocketVoiceRequestMixin:
    def _build_voice_turn_request(
        self,
        *,
        context: VoiceTurnContext,
        payload_metadata: Any = None,
    ) -> ConversationTurnRequest:
        metadata = {
            "voice_mode": True,
            "voice_transport": "websocket",
            "voice_full_duplex": True,
            "voice_turn_id": context.turn_id,
            "voice_capture_id": context.capture_id,
        }
        if isinstance(payload_metadata, dict):
            metadata.update(sanitize_public_request_metadata(payload_metadata))
            metadata["voice_mode"] = True
            metadata["voice_transport"] = "websocket"
            metadata["voice_full_duplex"] = True
        metadata["voice_turn_id"] = context.turn_id
        metadata["voice_capture_id"] = context.capture_id
        return ConversationTurnRequest(
            ai_instance_id=context.ai_instance_id,
            session_id=context.session_id,
            session_seed=context.session_seed,
            user_message=context.user_text,
            attachments=context.attachments,
            metadata=metadata,
            input_type="voice",
        )

    @staticmethod
    def _normalize_voice_attachments(raw_attachments: Any) -> list[dict[str, Any]] | None:
        attachments = raw_attachments
        if isinstance(attachments, str):
            try:
                attachments = json.loads(attachments)
            except json.JSONDecodeError:
                return None
        if not isinstance(attachments, list):
            return None
        return normalize_request_attachments(attachments)

    @staticmethod
    def _is_realtime_voice_payload(payload: dict[str, Any]) -> bool:
        candidate = payload.get("realtime") or payload.get("realtime_config")
        return isinstance(candidate, dict) and bool(candidate.get("provider"))


__all__ = ["WebSocketVoiceRequestMixin"]
