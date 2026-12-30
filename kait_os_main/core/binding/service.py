# Binding Service Implementation
"""
BindingService: Binding AI의 핵심 오케스트레이터.

BindingRequest를 받아 AI를 호출하고 BindingResult를 반환합니다.

핵심 철학:
- AI는 "대답"하지 않습니다. "값을 채울" 뿐입니다.
- 프롬프트에 메타인지를 명확히 주입합니다.

Reference: docs/BINDING_AI_ARCHITECTURE.md - Section 4, 5.3
"""

import json
import logging
from collections.abc import Mapping
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from kait_os_main.contracts.browser import canonicalize_visible_browser_slot_type
from kait_os_main.core.binding.context import BindingFocusElement
from kait_os_main.core.binding.logic import (
    build_system_prompt,
    detect_payload_type,
    extract_response_payload,
)
from kait_os_main.core.binding.request import BindingRequest
from kait_os_main.core.binding.result import BindingResult
from kait_os_main.core.common.content import build_multimodal_ucf, is_multimodal
from kait_os_main.core.common.error_payload import extract_error_message, normalize_error_payload
from kait_os_main.core.common.events import (
    build_tool_lifecycle_state,
    normalize_stream_events_for_sse_passthrough,
)
from kait_os_main.core.common.payload_text import coerce_payload_text
from kait_os_main.core.common.uuid_utils import extract_user_id_candidate, resolve_user_uuid
from kait_os_main.core.viewport.manager import get_viewport_manager
from kait_os_main.utils.json_utils import safe_json_dumps

logger = logging.getLogger(__name__)


class BindingService:
    """
    Binding AI 서비스.

    BindingRequest를 받아 AI Instance를 통해 호출하고 BindingResult를 반환합니다.

    핵심:
    - AI Instance 기반 호출 (Gallery AI 바인딩 패턴)
    - 대화체 응답 필터링
    - Backend Pull: Viewport에서 직접 컨텍스트 조회
    """

    def __init__(self, db_session=None, *, unit_of_work=None):
        """
        Service 초기화.

        Args:
            db_session: Legacy bound DB session.
            unit_of_work: Bounded DB phase owner used by streaming/runtime paths.
        """
        self.db = db_session
        if unit_of_work is None and db_session is None:
            from kait_os_main.core.orchestration.dependencies import get_orchestration_dependencies

            unit_of_work = get_orchestration_dependencies().unit_of_work
        self.unit_of_work = unit_of_work

    @asynccontextmanager
    async def _db_phase(self, purpose: str):
        if self.db is not None:
            yield self.db
            return
        if self.unit_of_work is None:
            yield None
            return
        async with self.unit_of_work.open(purpose) as phase_db:
            yield phase_db

    @staticmethod
    def _to_text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        return str(value)

    @classmethod
    def _build_focus_from_browser_state(cls, state: Mapping[str, Any]) -> BindingFocusElement | None:
        tag_name = cls._to_text(state.get("tagName")).strip()
        tag_upper = tag_name.upper()
        is_editable = tag_upper in {"INPUT", "TEXTAREA", "SELECT"} or bool(state.get("isContentEditable"))
        value_text = cls._to_text(state.get("value"))

        if not is_editable and not value_text:
            return None

        attributes: dict[str, str] = {}
        for key in ("className", "name", "type", "ariaLabel", "role"):
            raw = cls._to_text(state.get(key)).strip()
            if raw:
                attributes[key] = raw

        return BindingFocusElement(
            element_id=cls._to_text(state.get("id")).strip() or None,
            element_type=tag_name.lower() or None,
            current_value=value_text or None,
            placeholder=cls._to_text(state.get("placeholder")).strip() or None,
            attributes=attributes,
        )

    @staticmethod
    def _resolve_user_id(user: Any) -> UUID | None:
        """Binding 사용자 식별자 추출 (fail-closed)."""
        if user is None:
            return None

        resolved = resolve_user_uuid(user)
        if resolved is not None:
            return resolved

        raw_user_id = extract_user_id_candidate(user)
        if raw_user_id is None:
            return None
        raw_text = str(raw_user_id).strip()
        if not raw_text:
            return None

        raise ValueError("BindingService user_id가 유효한 UUID 형식이 아닙니다.")

    @classmethod
    def _flatten_viewport_context_payload(cls, payload: Mapping[str, Any]) -> dict[str, Any]:
        state = payload.get("state")
        flattened: dict[str, Any] = dict(state) if isinstance(state, Mapping) else {}
        focus_payload = payload.get("focus_element")
        if isinstance(focus_payload, Mapping):
            element_type = cls._to_text(focus_payload.get("element_type") or focus_payload.get("tagName")).strip()
            if element_type:
                flattened.setdefault("tagName", element_type.upper())
                flattened.setdefault("type", element_type)
                flattened.setdefault("isContentEditable", element_type.lower() == "contenteditable")
            current_value = cls._to_text(focus_payload.get("current_value") or focus_payload.get("value")).strip()
            if current_value:
                flattened.setdefault("value", current_value)
            placeholder = cls._to_text(focus_payload.get("placeholder")).strip()
            if placeholder:
                flattened.setdefault("placeholder", placeholder)
            element_id = cls._to_text(focus_payload.get("element_id") or focus_payload.get("id")).strip()
            if element_id:
                flattened.setdefault("id", element_id)
            attributes = focus_payload.get("attributes")
            if isinstance(attributes, Mapping):
                for key in ("className", "name", "type", "ariaLabel", "role"):
                    raw = cls._to_text(attributes.get(key)).strip()
                    if raw:
                        flattened.setdefault(key, raw)

        screenshot_base64 = cls._to_text(payload.get("screenshot_base64")).strip()
        if screenshot_base64:
            flattened.setdefault("screenshot_base64", screenshot_base64)

        url = cls._to_text(flattened.get("url") or flattened.get("current_url") or payload.get("url")).strip()
        if url:
            flattened["url"] = url
        title = cls._to_text(flattened.get("title") or flattened.get("current_title") or payload.get("title")).strip()
        if title:
            flattened["title"] = title
        return flattened

    async def _fetch_realtime_context(self, viewport_id: str) -> dict[str, Any]:
        """
        Active Viewport에서 실시간 컨텍스트를 조회합니다.
        (Frontend Push 데이터에 의존하지 않고 Backend가 직접 Pull)
        """
        if not viewport_id:
            return {}

        try:
            manager = get_viewport_manager()
            session = await manager.get_session(viewport_id, resolve_remote=True)
            if session is None:
                return {}

            logger.info(
                "[BindingService] Pulling realtime context from viewport session %s (slot=%s)",
                viewport_id,
                getattr(session, "slot_type", "unknown"),
            )

            session_slot_type = getattr(session, "slot_type", None)
            normalized_session_slot_type = canonicalize_visible_browser_slot_type(session_slot_type) or session_slot_type
            if normalized_session_slot_type in {"browser", "chromium_browser", "browser_use"}:
                try:
                    live_result = await session.handle_action("get_state", {})
                    if isinstance(live_result, Mapping) and live_result.get("success"):
                        live_payload = self._flatten_viewport_context_payload({"state": dict(live_result)})
                        if live_payload:
                            return live_payload
                except Exception as exc:
                    logger.warning(f"[BindingService] Viewport get_state pull failed: {exc}")

            envelope = await session.build_viewport_context_async(profile="fill", budget={"source": "binding_realtime_pull"})
            payload = envelope.to_binding_context_dict(user_id=session.user_id)
            flattened = self._flatten_viewport_context_payload(payload)
            if flattened:
                logger.info(
                    "[BindingService] Successfully pulled viewport-authored context: %s",
                    flattened.get("url") or getattr(session, "slot_type", "unknown"),
                )
            return flattened

        except Exception as e:
            logger.error(f"[BindingService] Failed to fetch realtime context: {e}")

        return {}

    @staticmethod
    def _should_pull_realtime_context(request: BindingRequest) -> bool:
        """
        Canonical viewport-authored context is already a frozen turn input.
        Only legacy callers without viewport_context should trigger backend pull.
        """
        if request.context_origin != "legacy_bridge":
            return False
        if not request.viewport_id:
            return False
        normalized_viewport_type = canonicalize_visible_browser_slot_type(request.viewport_type) or request.viewport_type
        return normalized_viewport_type in {"browser", "chromium_browser", "browser_use"}

    def _merge_realtime_browser_context(self, request: BindingRequest, server_context: Mapping[str, Any]) -> None:
        if not server_context:
            return

        current_state = request.state
        previous_url = self._to_text(current_state.get("url")).strip()
        server_url = self._to_text(server_context.get("url")).strip()

        # A. Page Identity (Trust Server)
        current_state["url"] = server_context.get("url", current_state.get("url"))
        current_state["title"] = server_context.get("title", current_state.get("title"))
        current_state["selection"] = server_context.get("selection") or current_state.get("selection")
        page_changed = bool(previous_url and server_url and previous_url != server_url)

        # B. Focus & Content
        srv_tag = self._to_text(server_context.get("tagName", "BODY")).upper()
        cur_tag = self._to_text(current_state.get("tagName", "BODY")).upper()

        server_has_focus = srv_tag in ["INPUT", "TEXTAREA", "SELECT", "IFRAME"] or bool(
            server_context.get("isContentEditable")
        )
        frontend_has_focus = cur_tag in ["INPUT", "TEXTAREA"]

        if server_has_focus:
            # Server found a deep/valid input. It has the best data (Deep Script). Use it.
            current_state.update(server_context)
            request.set_focus_element(self._build_focus_from_browser_state(server_context))
            logger.info(f"[BindingService] Using Server Context (Deep Focus): {srv_tag}")
        elif frontend_has_focus and not server_has_focus and not page_changed:
            # Server lost focus (Blur due to UI), but Frontend snapshot had it. Keep Frontend Focus.
            # But enrich with Server's nearby context if available
            logger.info(f"[BindingService] Preserving Frontend Focus ({cur_tag}) over Server Blur ({srv_tag})")
            if "context" in server_context:
                current_state["context"] = server_context["context"]
        else:
            # Generic merge or page transition: server context should replace stale page-bound focus.
            current_state.update(server_context)
            request.set_focus_element(self._build_focus_from_browser_state(server_context))
            if page_changed:
                logger.info(
                    "[BindingService] Page changed (%s -> %s), dropped stale frontend focus and merged server context",
                    previous_url,
                    server_url,
                )
            else:
                logger.info(f"[BindingService] Merging Server Context (Generic): {srv_tag}")

    @staticmethod
    def _resolve_request_attachments(request: BindingRequest) -> list[dict[str, Any]]:
        if request.context_origin == "viewport_authored":
            return [dict(attachment) for attachment in request.viewport_context.attachments]
        return [dict(attachment) for attachment in request.attachments]

    @staticmethod
    def _get_request_utcp_manuals() -> dict[str, dict[str, Any]]:
        from kait_os_main.tools.tool_registry import get_request_utcp_manuals

        return get_request_utcp_manuals()

    @staticmethod
    def _set_request_utcp_manuals(manuals: dict[str, dict[str, Any]] | None) -> None:
        from kait_os_main.tools.tool_registry import set_request_utcp_manuals

        set_request_utcp_manuals(manuals)

    @staticmethod
    def _clear_request_utcp_manuals() -> None:
        from kait_os_main.tools.tool_registry import clear_request_utcp_manuals

        clear_request_utcp_manuals()

    async def _merge_request_user_tools(self, *, user_id: UUID, ai_instance_id: UUID) -> int:
        from kait_os_main.tools.tool_registry import merge_user_utcp_manuals

        return await merge_user_utcp_manuals(
            db=self.db,
            user_id=user_id,
            ai_instance_id=ai_instance_id,
        )

    @asynccontextmanager
    async def _binding_tool_manual_scope(self, *, ai_instance_id: UUID | None, user: Any):
        previous_manuals = self._get_request_utcp_manuals()
        restore_previous = bool(previous_manuals)
        user_id = self._resolve_user_id(user)

        try:
            self._clear_request_utcp_manuals()
            if user_id and ai_instance_id:
                async with self._db_phase("binding.tool_manuals") as phase_db:
                    loaded_count = 0
                    if phase_db is not None:
                        previous_db = self.db
                        self.db = phase_db
                        try:
                            loaded_count = await self._merge_request_user_tools(
                                user_id=user_id,
                                ai_instance_id=ai_instance_id,
                            )
                        finally:
                            self.db = previous_db
                logger.info(
                    "[BindingService] Loaded %s user tools into request-scoped manuals for ai=%s",
                    loaded_count,
                    ai_instance_id,
                )
            yield
        finally:
            if restore_previous:
                self._set_request_utcp_manuals(previous_manuals)
            else:
                self._clear_request_utcp_manuals()

    async def fill(self, request: BindingRequest, user=None) -> BindingResult:
        """
        Fill 모드: 빈 칸에 채울 값 생성.

        AI Instance를 통해 호출합니다. AI가 선택되지 않은 경우
        사용자의 기본 AI Instance를 시도하고, 없으면 에러를 반환합니다.

        Args:
            request: BindingRequest
            user: 현재 사용자 (AI Instance 사용 시 필요)

        Returns:
            BindingResult with payload
        """
        logger.info(
            f"[BindingService] Fill request: viewport={request.viewport_type}, "
            f"ai_id={request.binding_ai_id}, intent={request.intent[:50]}..."
        )
        # Debug: Check if rich context is arriving
        logger.info(f"[BindingService] Rich Context State: {request.state}")

        try:
            if self._should_pull_realtime_context(request):
                server_context = await self._fetch_realtime_context(request.viewport_id)
                self._merge_realtime_browser_context(request, server_context)

            # 검증: AI Instance가 필수
            if not request.binding_ai_id:
                # 사용자의 기본 AI Instance 시도
                if user:
                    default_ai_id = await self._get_user_default_ai(user)
                    if default_ai_id:
                        logger.info(f"[BindingService] Using user's default AI: {default_ai_id}")
                        request.binding_ai_id = default_ai_id
                    else:
                        return BindingResult.failure(
                            "Binding AI가 선택되지 않았습니다. AI Instance를 먼저 선택해주세요."
                        )
                else:
                    return BindingResult.failure("Binding AI가 선택되지 않았습니다. AI Instance를 먼저 선택해주세요.")

            if not user:
                return BindingResult.failure("사용자 정보가 없습니다. 로그인 상태를 확인해주세요.")

            # AI Instance를 통해 호출
            return await self._fill_via_orchestrator(request, user)

        except Exception as e:
            logger.error(f"[BindingService] Fill failed: {e}", exc_info=True)
            return BindingResult.failure(extract_error_message(e))

    async def _fill_via_orchestrator(self, request: BindingRequest, user) -> BindingResult:
        """
        AI Instance를 통해 Fill 수행.

        기존 AI Instance의 설정(모델, 파이프라인 등)을 그대로 사용합니다.
        Binding 전용 프롬프트를 시스템 프롬프트에 추가하여 대화체 응답을 방지합니다.
        """
        from kait_os_main.core.runtime.service_ports import get_orchestrator_manager

        orchestrator_manager = get_orchestrator_manager()

        logger.info(f"[BindingService] Using AI Instance: {request.binding_ai_id}")

        # Orchestrator를 통해 AI Instance 가져오기
        orchestrator = await orchestrator_manager.get_orchestrator(
            ai_instance_id=request.binding_ai_id,
            user=user,
        )

        # Binding 전용 프롬프트 생성
        binding_system_prompt = build_system_prompt(request, mode="fill")
        user_prompt = request.get_prompt_context()

        # AI Instance의 기존 설정을 사용하여 호출
        # 시스템 프롬프트에 Binding 메타인지를 주입
        combined_prompt = f"{binding_system_prompt}\n\n---\n\nUser Request: {user_prompt}"
        effective_attachments = self._resolve_request_attachments(request)
        input_type = "multimodal" if effective_attachments else "text"

        # Orchestrator의 one-shot 호출 메서드 사용
        if not hasattr(orchestrator, "process_one_shot"):
            return BindingResult.failure(
                "선택된 AI Instance가 Binding을 지원하지 않습니다. 다른 AI Instance를 선택해주세요."
            )

        async with self._binding_tool_manual_scope(
            ai_instance_id=request.binding_ai_id,
            user=user,
        ):
            result = await orchestrator.process_one_shot(
                db=None if self.unit_of_work is not None else self.db,
                unit_of_work=self.unit_of_work,
                ai_instance_id=request.binding_ai_id,
                prompt=combined_prompt,
                override_system_prompt=binding_system_prompt,
                attachments=effective_attachments,
                input_type=input_type,
            )

        # 응답 추출 (구조화 payload 보존)
        response_payload = extract_response_payload(result)

        # 응답 검증
        if response_payload is None:
            return BindingResult.failure("AI가 빈 응답을 반환했습니다.")
        if isinstance(response_payload, str) and response_payload.strip() == "":
            return BindingResult.failure("AI가 빈 응답을 반환했습니다.")

        binding_result = BindingResult.success_fill(
            payload=response_payload,
            payload_type=detect_payload_type(response_payload),
        )

        # 대화체 검증 로깅
        if binding_result.is_conversational:
            logger.warning(
                "[BindingService] Conversational response detected: %s...",
                coerce_payload_text(response_payload, default="")[:100],
            )

        logger.info(
            f"[BindingService] Fill completed: payload_type={binding_result.payload_type}, "
            f"conversational={binding_result.is_conversational}"
        )
        return binding_result

    async def stream_fill(self, request: BindingRequest, user=None):
        """
        Fill 모드 (스트리밍): 빈 칸에 채울 값 생성 (SSE Generator).
        """
        logger.info(
            f"[BindingService] Stream Fill request: viewport={request.viewport_type}, "
            f"ai_id={request.binding_ai_id}, intent={request.intent[:50]}..."
        )

        try:
            def _sse_event(event_name: str, data: Any) -> str:
                payload = data
                if event_name == "error":
                    payload = normalize_error_payload(data, default_code="binding_error")
                return f"data: {safe_json_dumps({'event': event_name, 'data': payload}, ensure_ascii=False)}\n\n"

            # 1. 서버 사이드 실시간 컨텍스트 조회 (Backend Truth)
            if self._should_pull_realtime_context(request):
                server_context = await self._fetch_realtime_context(request.viewport_id)
                self._merge_realtime_browser_context(request, server_context)

            # AI Instance ID Resolve
            ai_id = request.binding_ai_id
            if not ai_id and user:
                ai_id = await self._get_user_default_ai(user)

            if not ai_id:
                yield _sse_event(
                    "error",
                    {
                        "message": "Binding AI가 선택되지 않았습니다. AI Instance를 먼저 선택해주세요.",
                        "code": "binding_ai_missing",
                    },
                )
                return

            if not user:
                yield _sse_event(
                    "error",
                    {
                        "message": "로그인 상태를 확인해주세요.",
                        "code": "binding_auth_required",
                    },
                )
                return

            # ✅ Ephemeral Session 사용 (Gallery AI와 동일한 인프라)
            # - 아키텍처 일관성: 모든 Binding AI가 동일한 패턴 사용
            # - 확장성: 도구 호출 히스토리 등 컨텍스트 유지 가능
            # - 부하 미미: 인메모리 딕셔너리에 세션 객체 추가 정도
            from kait_os_main.core.sessions.ephemeral import ephemeral_manager

            session = ephemeral_manager.get_or_create(
                session_id=None,  # 매번 새 세션 생성
                owner_id=user.user_id,
                ttl_seconds=300,  # 5분 TTL (Binding은 짧은 세션)
                max_messages=10,  # Binding은 적은 히스토리
            )
            session_id = session.session_id
            logger.info(f"[BindingService] Using ephemeral session: {session_id}")

            from kait_os_main.core.runtime.service_ports import get_orchestrator_manager

            orchestrator_manager = get_orchestrator_manager()

            orchestrator = await orchestrator_manager.get_orchestrator(
                ai_instance_id=ai_id,
                user=user,
            )

            # Binding 전용 프롬프트 (시스템 프롬프트 Override)
            binding_system_prompt = build_system_prompt(request, mode="fill")
            user_prompt = request.get_prompt_context()

            # System Prompt Override via filter_params
            filter_params = {"override_system_prompt": binding_system_prompt}

            # Combine prompts (Text Part)
            combined_prompt_text = f"{binding_system_prompt}\n\n---\n\nUser Request: {user_prompt}"
            effective_attachments = self._resolve_request_attachments(request)

            # ✅ Handle Multimodal Input via Standard Utility
            effective_user_input = build_multimodal_ucf(combined_prompt_text, effective_attachments)
            if effective_attachments and isinstance(effective_user_input, list):
                logger.info(f"[BindingService] Using Multimodal Input ({len(effective_user_input)} parts)")

            logger.info(f"[BindingService] Streaming via orchestrator for AI {ai_id}, session {session_id}")

            # 스트리밍 실행 (Pass-through for consistency with Gallery AI)
            accumulated_payload: Any = ""
            stream_error_payload: dict[str, Any] | None = None

            # Helper: SSE 이벤트에서 콘텐츠 추출 (완전한 응답 구성을 위해)
            def _extract_content(sse_str: str) -> tuple[Any, bool, bool, dict[str, Any] | None]:
                try:
                    for line in sse_str.split("\n"):
                        if line.startswith("data:"):
                            d = json.loads(line[5:])
                            if not isinstance(d, dict):
                                continue
                            evt = d.get("event")
                            val = d.get("data", {})
                            if evt == "error":
                                error_payload = normalize_error_payload(val, default_code="binding_upstream_error")
                                return None, False, True, error_payload
                            if evt in ["content", "content_chunk", "llm_token"]:
                                # delta 텍스트를 우선 사용하고, 없으면 원본 payload를 그대로 유지한다.
                                if isinstance(val, dict):
                                    delta = val.get("delta", {})
                                    if isinstance(delta, dict) and delta.get("text") is not None:
                                        content = delta.get("text")
                                    else:
                                        content = val.get("content")
                                else:
                                    content = val
                                return content, False, False, None
                            elif evt in {"complete", "pipeline_end", "pipeline_complete"}:
                                # Final response payload should preserve structured content
                                content = extract_response_payload({"event": evt, "data": val})
                                return content, True, False, None
                except (json.JSONDecodeError, KeyError, TypeError) as e:
                    # SSE 파싱 실패 시 debug 로깅 (Silent Failure 방지)
                    logger.debug(f"[BindingService] SSE content extraction failed: {e}")
                return None, False, False, None

            # Determine Input Type
            current_input_type = "multimodal" if is_multimodal(effective_user_input) else "text"
            tool_lifecycle_state = build_tool_lifecycle_state()

            # Use yield_original_event=False to get standard SSE strings handled by Orchestrator
            async with self._binding_tool_manual_scope(
                ai_instance_id=ai_id,
                user=user,
            ):
                async for sse_event in orchestrator.stream_turn(
                    db=None if self.unit_of_work is not None else self.db,
                    unit_of_work=self.unit_of_work,
                    ai_instance_id=ai_id,
                    user_input=effective_user_input,
                    session_id=session_id,
                    attachments=effective_attachments,
                    input_type=current_input_type,
                    filter_params=filter_params,
                    yield_original_event=False,
                ):
                    normalized_stream_events = normalize_stream_events_for_sse_passthrough(
                        sse_event,
                        tool_lifecycle_state=tool_lifecycle_state,
                    )
                    for formatted_event in normalized_stream_events:
                        chunk, is_final, is_error, error_payload = _extract_content(formatted_event)

                        if is_error:
                            stream_error_payload = error_payload or normalize_error_payload(
                                "Binding stream failed", default_code="binding_stream_error"
                            )
                            yield _sse_event("error", stream_error_payload)
                            break

                        if is_final:
                            accumulated_payload = "" if chunk is None else chunk
                        elif chunk is not None and chunk != "":
                            if isinstance(chunk, str):
                                if isinstance(accumulated_payload, str):
                                    accumulated_payload += chunk
                                elif accumulated_payload in (None, ""):
                                    accumulated_payload = chunk
                                else:
                                    logger.debug(
                                        "[BindingService] Ignoring text chunk because structured payload is already accumulated"
                                    )
                            else:
                                accumulated_payload = chunk

                        yield formatted_event

                    if stream_error_payload:
                        break

            if stream_error_payload:
                logger.warning(
                    "[BindingService] Stream ended with upstream error: %s",
                    stream_error_payload.get("message"),
                )
                return

            # Final Completion Event (Required by Binding Protocol)
            final_payload = "" if accumulated_payload is None else accumulated_payload
            yield _sse_event(
                "complete",
                {
                    "payload": final_payload,
                    "payload_type": detect_payload_type(final_payload),
                    "success": True,
                },
            )

        except Exception as e:
            logger.error(f"[BindingService] Stream Fill failed: {e}", exc_info=True)
            yield _sse_event("error", normalize_error_payload(e, default_code="binding_stream_exception"))

    async def _get_user_default_ai(self, user) -> UUID | None:
        """사용자의 기본 AI Instance ID 가져오기."""
        user_id = self._resolve_user_id(user)
        if not user_id:
            return None

        from sqlalchemy import select
        from sqlalchemy.exc import SQLAlchemyError

        from kait_os_main.db_models.cognitive_architecture import AIInstance

        try:
            async with self._db_phase("binding.default_ai") as phase_db:
                if phase_db is None:
                    return None
                # 사용자 소유 AI 인스턴스 중 최신 생성 항목을 기본값으로 사용
                result = await phase_db.execute(
                    select(AIInstance.ai_instance_id)
                    .where(AIInstance.user_id == user_id)
                    .order_by(AIInstance.created_at.desc())
                    .limit(1)
                )
                row = result.scalar_one_or_none()
                return row if row else None
        except SQLAlchemyError as exc:
            logger.error("[BindingService] Failed to get default AI for user_id=%s: %s", user_id, exc, exc_info=True)
            raise RuntimeError("기본 AI Instance 조회에 실패했습니다.") from exc

    async def execute(self, request: BindingRequest, user=None) -> BindingResult:
        """
        통합 진입점. Binding API 계약은 fill 모드만 허용한다.
        """
        if request.mode != "fill":
            return BindingResult.failure(f"Unknown mode: {request.mode}")
        return await self.fill(request, user=user)
