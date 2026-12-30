"""Realtime processor type bridging Layer 1 execution to Layer 5 realtime_direct."""

from __future__ import annotations

import asyncio
from typing import Any

from kait_os_main.core.realtime_direct import (
    RealtimeSessionConfig,
    get_realtime_provider_registry,
)

from ..base import ProcessorType


class RealtimeProcessorType(ProcessorType):
    """Session-oriented processor for provider-native realtime voice runtimes."""

    def supports_streaming(self) -> bool:
        return True

    def get_required_config_keys(self) -> list[str]:
        return ["provider"]

    def get_optional_config_keys(self) -> list[str]:
        return [
            "action",
            "model",
            "voice",
            "stt_model",
            "tts_model",
            "audio_format",
            "turn_detection",
            "receive_timeout_seconds",
            "max_events",
            "commit_turn",
            "interrupt_reason",
        ]

    async def execute(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ) -> dict[str, Any]:
        registry = get_realtime_provider_registry()
        available_providers = registry.list_types()

        provider_name = str(config.get("provider") or "").strip().lower()
        if not provider_name:
            return self.error_result("Realtime processor requires config.provider")

        manifest = registry.get_manifest(provider_name)
        if manifest is None:
            return self.error_result(
                f"Unsupported realtime provider: {provider_name}",
                error_type="RealtimeProviderNotFound",
            )

        action = str(config.get("action") or "describe").strip().lower()
        session_config = self._build_session_config(config)

        if action == "describe":
            return self.success_result(
                output=f"Realtime processor is configured for provider '{provider_name}'.",
                metadata={
                    "action": action,
                    "provider": provider_name,
                    "available_providers": available_providers,
                    "provider_manifest": manifest,
                    "session_config": session_config.model_dump(by_alias=True),
                },
            )

        provider = registry.create_provider(provider_name)
        session = await provider.connect(session_config)
        try:
            sent_text = self._extract_text_input(input_data)
            if sent_text:
                await session.send_text(sent_text)

            audio_payload = input_data.get("audio_bytes")
            if isinstance(audio_payload, (bytes, bytearray)) and audio_payload:
                await session.send_audio(bytes(audio_payload))

            if config.get("interrupt_reason"):
                await session.interrupt(reason=str(config.get("interrupt_reason")))

            if bool(config.get("commit_turn", True)):
                await session.commit_turn()

            events = await self._collect_probe_events(
                session,
                timeout_seconds=float(config.get("receive_timeout_seconds") or 0.05),
                max_events=int(config.get("max_events") or 8),
            )
            transcript_parts = [
                event.get("transcript", {}).get("text", "")
                for event in events
                if isinstance(event.get("transcript"), dict)
            ]
            output = "\n".join(part for part in transcript_parts if part).strip()
            if not output:
                output = f"Realtime probe completed via provider '{provider_name}'."

            return self.success_result(
                output=output,
                metadata={
                    "action": action,
                    "provider": provider_name,
                    "available_providers": available_providers,
                    "provider_manifest": manifest,
                    "session_config": session_config.model_dump(by_alias=True),
                    "events": events,
                },
            )
        finally:
            await session.close()

    async def stream(
        self, input_data: dict[str, Any], context: dict[str, Any], config: dict[str, Any]
    ):
        result = await self.execute(input_data, context, config)
        metadata = result.get("metadata") or {}
        events = metadata.get("events") or []
        if isinstance(events, list) and events:
            for event in events:
                yield {"event": "realtime_event", "data": event}
        yield result

    @staticmethod
    def _build_session_config(config: dict[str, Any]) -> RealtimeSessionConfig:
        payload: dict[str, Any] = {
            "provider": str(config.get("provider") or "").strip().lower(),
            "model": config.get("model"),
            "voice": config.get("voice"),
            "sttModel": config.get("stt_model") or config.get("sttModel"),
            "ttsModel": config.get("tts_model") or config.get("ttsModel"),
            "audioFormat": config.get("audio_format") or config.get("audioFormat") or {},
            "turnDetection": config.get("turn_detection") or config.get("turnDetection"),
            "metadata": dict(config.get("metadata") or {}),
        }
        return RealtimeSessionConfig.model_validate(payload)

    @staticmethod
    def _extract_text_input(input_data: dict[str, Any]) -> str:
        if isinstance(input_data.get("text"), str):
            return str(input_data.get("text") or "").strip()
        if isinstance(input_data.get("content"), str):
            return str(input_data.get("content") or "").strip()
        if isinstance(input_data.get("query"), str):
            return str(input_data.get("query") or "").strip()
        return ""

    @staticmethod
    async def _collect_probe_events(session, *, timeout_seconds: float, max_events: int) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        receive_iter = session.receive()
        for _ in range(max(1, max_events)):
            try:
                event = await asyncio.wait_for(receive_iter.__anext__(), timeout=max(0.01, timeout_seconds))
            except StopAsyncIteration:
                break
            except TimeoutError:
                break
            events.append(event.model_dump(by_alias=True) if hasattr(event, "model_dump") else dict(event))
        return events
