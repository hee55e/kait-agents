"""Messenger streaming progress callback mixin."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from kait_os_main.core.common.content import ensure_ucf, extract_text

logger = logging.getLogger(__name__)


class _BridgeProgressStream:
    """도구 재귀 이벤트를 메신저 메시지 분할 전송으로 변환한다."""

    def __init__(
        self,
        *,
        handler: Any,
        adapter: Any,
        credentials: dict[str, str],
        message: Any,
        runtime_state: dict[str, Any],
    ) -> None:
        self._handler = handler
        self._adapter = adapter
        self._credentials = credentials
        self._message = message
        self._runtime_state = runtime_state
        self._token_buffer: list[str] = []
        self._has_primary_stream_tokens = False
        self._has_any_phase_text = False
        self._last_tool_segment_text: str | None = None
        self._emitted_tool_usage_keys: set[str] = set()

    @staticmethod
    def _extract_text_from_event_data(data: dict[str, Any]) -> str:
        if not isinstance(data, dict):
            return ""
        delta = data.get("delta")
        if isinstance(delta, dict):
            delta_text = delta.get("text")
            if isinstance(delta_text, str) and delta_text:
                return delta_text
        for key in ("content", "token", "text"):
            value = data.get(key)
            if isinstance(value, str) and value:
                return value
        return ""

    @staticmethod
    def _extract_final_text(data: dict[str, Any]) -> str:
        final_response = data.get("final_response")
        if final_response in (None, ""):
            return ""
        try:
            return extract_text(ensure_ucf(final_response)).strip()
        except Exception:
            return str(final_response).strip()

    async def _emit_text_segment(self, text: str, *, count_as_streamed_text: bool = True) -> None:
        segment = text.strip()
        if not segment:
            return

        await self._handler._send_bridge_progress_message(
            adapter=self._adapter,
            credentials=self._credentials,
            message=self._message,
            text=segment,
            runtime_state=self._runtime_state,
        )
        if count_as_streamed_text:
            self._runtime_state["streamed_text_count"] = int(self._runtime_state.get("streamed_text_count", 0) or 0) + 1
            self._runtime_state["streamed_text_chars"] = int(
                self._runtime_state.get("streamed_text_chars", 0) or 0
            ) + len(segment)

    @staticmethod
    def _extract_tool_label(data: dict[str, Any]) -> str:
        for key in ("tool_name", "name"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    @staticmethod
    def _extract_tool_usage_key(data: dict[str, Any]) -> str | None:
        for key in ("tool_call_id", "tool_use_id", "tool_id", "call_id", "id"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        nested = data.get("data")
        if isinstance(nested, dict):
            for key in ("tool_call_id", "tool_use_id", "tool_id", "call_id", "id"):
                value = nested.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None

    def _build_tool_status_segment(self, *, event_type: str, data: dict[str, Any]) -> str | None:
        label = self._extract_tool_label(data)
        if not label:
            return None
        if event_type in ("tool_call", "tool_call_start", "native_tool_call"):
            return f"🛠️ {label}"
        return None

    async def _emit_tool_status_segment(self, *, event_type: str, data: dict[str, Any]) -> None:
        segment = self._build_tool_status_segment(event_type=event_type, data=data)
        if not segment:
            return
        usage_key = self._extract_tool_usage_key(data)
        if usage_key:
            dedupe_key = f"tool_usage:{usage_key}"
            if dedupe_key in self._emitted_tool_usage_keys:
                return
        else:
            dedupe_key = None
        if self._last_tool_segment_text == segment:
            return
        await self._emit_text_segment(segment, count_as_streamed_text=False)
        if dedupe_key:
            self._emitted_tool_usage_keys.add(dedupe_key)
        self._last_tool_segment_text = segment

    def _reset_phase_state(self) -> None:
        self._has_primary_stream_tokens = False
        self._has_any_phase_text = False

    async def _flush_buffer(self, *, reset_phase: bool = False) -> None:
        if not self._token_buffer:
            if reset_phase:
                self._reset_phase_state()
            return

        joined = "".join(self._token_buffer)
        self._token_buffer.clear()
        await self._emit_text_segment(joined)
        if reset_phase:
            self._reset_phase_state()

    async def finalize(self) -> None:
        await self._flush_buffer(reset_phase=False)
        await self._handler._finalize_bridge_progress_stream(
            adapter=self._adapter,
            credentials=self._credentials,
            message=self._message,
            runtime_state=self._runtime_state,
        )

    async def handle_event(self, event_type: str, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return

        if event_type == "llm_token":
            token_text = self._extract_text_from_event_data(data)
            if token_text:
                self._token_buffer.append(token_text)
                self._has_primary_stream_tokens = True
                self._has_any_phase_text = True
                self._runtime_state["first_token_received"] = True
            return

        if event_type == "final_chunk":
            if self._has_primary_stream_tokens:
                return
            token_text = self._extract_text_from_event_data(data)
            if token_text:
                self._token_buffer.append(token_text)
                self._has_any_phase_text = True
                self._runtime_state["first_token_received"] = True
            return

        if event_type in ("intermediate_token", "content", "content_chunk"):
            if self._has_primary_stream_tokens:
                return
            token_text = self._extract_text_from_event_data(data)
            if token_text:
                self._token_buffer.append(token_text)
                self._has_any_phase_text = True
                self._runtime_state["first_token_received"] = True
            return

        if event_type in ("pipeline_end", "pipeline_complete", "pipeline_interrupted", "final_response"):
            await self._flush_buffer(reset_phase=False)
            if not self._has_any_phase_text:
                final_text = self._extract_final_text(data)
                if final_text:
                    await self._emit_text_segment(final_text)
            self._reset_phase_state()
            return

        if event_type in self._handler._FORCE_FLUSH_EVENT_TYPES:
            await self._flush_buffer(reset_phase=True)
            await self._emit_tool_status_segment(event_type=event_type, data=data)
            if event_type == "error":
                error_text = data.get("message") or data.get("error")
                if isinstance(error_text, str) and error_text.strip():
                    await self._emit_text_segment(f"[오류] {error_text.strip()}")


class MessengerStreamingMixin:
    """메신저 스트림 진행 메시지 전송 책임."""

    def create_tool_progress_callback(
        self,
        *,
        adapter: Any,
        credentials: dict[str, str],
        message: Any,
        state: dict[str, Any] | None = None,
    ) -> Callable[[str, dict[str, Any]], Awaitable[None]]:
        """재귀 스트림 텍스트를 턴 경계(tool_call/final)마다 분리 전송하는 콜백 생성."""
        runtime_state = state if isinstance(state, dict) else {}
        runtime_state.setdefault("streamed_text_count", 0)
        runtime_state.setdefault("streamed_text_chars", 0)

        stream = _BridgeProgressStream(
            handler=self,
            adapter=adapter,
            credentials=credentials,
            message=message,
            runtime_state=runtime_state,
        )
        runtime_state["finalize_callback"] = stream.finalize
        return stream.handle_event

    async def finalize_tool_progress_callback(self, state: dict[str, Any] | None) -> None:
        """콜백 종료 시 남아있는 토큰 버퍼를 전송한다."""
        if not isinstance(state, dict):
            return
        finalize_cb = state.get("finalize_callback")
        if not callable(finalize_cb):
            return
        try:
            await finalize_cb()
        except Exception as exc:
            logger.warning("Failed to finalize stream progress callback: %s", exc)
        finally:
            state.pop("finalize_callback", None)

    async def _send_bridge_progress_message(
        self,
        *,
        adapter: Any,
        credentials: dict[str, str],
        message: Any,
        text: str,
        runtime_state: dict[str, Any] | None = None,
    ) -> None:
        from ...messenger.adapters.base import MessengerResponse

        state = runtime_state if isinstance(runtime_state, dict) else {}
        if await self._send_bridge_progress_message_via_native_stream(
            adapter=adapter,
            credentials=credentials,
            message=message,
            text=text,
            runtime_state=state,
        ):
            return

        progress_response = MessengerResponse(
            text=text,
            chat_id=getattr(message, "chat_id", None),
            reply_to_message_id=getattr(message, "message_id", None) if getattr(message, "is_reply", False) else None,
            thread_id=getattr(message, "thread_id", None),
        )
        try:
            send_result = await adapter.send_multimodal_response(credentials, progress_response)
            if not send_result.get("success"):
                logger.warning("Failed to send bridge progress message: %s", send_result.get("error"))
        except Exception as exc:
            logger.warning("Bridge progress message send error: %s", exc)

    async def _send_bridge_progress_message_via_native_stream(
        self,
        *,
        adapter: Any,
        credentials: dict[str, str],
        message: Any,
        text: str,
        runtime_state: dict[str, Any],
    ) -> bool:
        start_stream = getattr(adapter, "start_text_stream", None)
        append_stream = getattr(adapter, "append_text_stream", None)
        stop_stream = getattr(adapter, "stop_text_stream", None)
        if not callable(start_stream) or not callable(append_stream) or not callable(stop_stream):
            return False
        if runtime_state.get("native_stream_disabled"):
            return False

        context = runtime_state.get("native_stream_context")
        if isinstance(context, dict):
            try:
                append_ok = bool(
                    await append_stream(
                        credentials=credentials,
                        stream_context=context,
                        text=text,
                    )
                )
            except Exception as exc:
                logger.warning("Bridge native stream append failed: %s", exc)
                append_ok = False
            if append_ok:
                return True
            runtime_state["native_stream_disabled"] = True
            runtime_state.pop("native_stream_context", None)
            with contextlib.suppress(Exception):
                await stop_stream(credentials=credentials, stream_context=context)
            return False

        try:
            new_context = await start_stream(
                credentials=credentials,
                message=message,
                initial_text=text,
            )
        except Exception as exc:
            logger.warning("Bridge native stream start failed: %s", exc)
            runtime_state["native_stream_disabled"] = True
            return False
        if isinstance(new_context, dict):
            runtime_state["native_stream_context"] = new_context
            return True
        runtime_state["native_stream_disabled"] = True
        return False

    async def _finalize_bridge_progress_stream(
        self,
        *,
        adapter: Any,
        credentials: dict[str, str],
        message: Any,
        runtime_state: dict[str, Any],
    ) -> None:
        del message
        stop_stream = getattr(adapter, "stop_text_stream", None)
        if not callable(stop_stream):
            return
        context = runtime_state.pop("native_stream_context", None)
        if not isinstance(context, dict):
            return
        with contextlib.suppress(Exception):
            await stop_stream(credentials=credentials, stream_context=context)
