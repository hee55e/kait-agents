# 파일명: tools/handlers/gemini_computer_use_handler.py
"""
Gemini Computer Use Handler for KAIT Browser Agent

Gemini Computer Use 지원 모델을 사용하여 브라우저를 제어하는 에이전트 핸들러.
Electron 직접 임베딩 브라우저를 제어하여 사용자의 로그인 세션을 유지합니다.

참조: https://ai.google.dev/gemini-api/docs/computer-use
"""

import asyncio
import base64
import json
import logging
from typing import Any

import kait_os_main.services.browser as browser_service_module
from google import genai
from google.genai import types
from google.genai.types import Content, Part
from kait_os_main.utils.logger import summarize_url_for_log

from ..base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)

# 화면 크기 상수
SCREEN_WIDTH = 1440
SCREEN_HEIGHT = 900
SUPPORTED_COMPUTER_USE_MODELS = {
    "gemini-2.5-computer-use-preview-10-2025",
    "gemini-3-pro-preview",
    "gemini-3-flash-preview",
}
DEFAULT_COMPUTER_USE_MODEL = "gemini-3-flash-preview"
DEFAULT_EXCLUDED_PREDEFINED_FUNCTIONS = ["drag_and_drop", "hover_at"]
BrowserAuthorityService = browser_service_module.BrowserAuthorityService


def _log_screenshot_metadata(size_kb: float, current_url: str) -> None:
    logger.info(
        "[Gemini Computer Use] Screenshot size: %.1fKB, URL: %s",
        size_kb,
        summarize_url_for_log(current_url),
    )


async def create_viewport(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ..viewport.manager import create_viewport as create_viewport_impl

    return await create_viewport_impl(*args, **kwargs)


async def viewport_action(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ..viewport.manager import viewport_action as viewport_action_impl

    return await viewport_action_impl(*args, **kwargs)


class GeminiComputerUseHandler(BaseHandler):
    """
    Gemini Computer Use 에이전트 핸들러

    Gemini 2.5 Computer Use Preview 모델의 공식 API 형식을 따름.
    - types.ComputerUse 도구 사용
    - 0-999 정규화 좌표 시스템
    - 전용 액션: click_at, type_text_at, scroll_document 등

    Electron 브라우저 사용:
    - 사용자가 보고 있는 브라우저에서 직접 작업
    - 로그인 세션 유지
    - 뷰포트 안에서 실시간 확인 가능
    """

    # HandlerRegistry 등록 정보
    PROVIDER_TYPES = {"gemini_computer_use"}
    CATEGORY = "simple"  # Electron WebSocket은 프론트엔드에서 관리
    REQUIRED_EXTRAS = set()

    def __init__(self, timeout_seconds: int = 300, db=None, user=None):
        self.timeout_seconds = timeout_seconds
        self.db = db
        self.user = user
        self.client = None
        self.viewport_id = None

    @staticmethod
    def _resolve_computer_use_model(raw_model: Any) -> tuple[str | None, str | None]:
        model = str(raw_model or "").strip()
        if not model:
            return DEFAULT_COMPUTER_USE_MODEL, None
        if model in SUPPORTED_COMPUTER_USE_MODELS:
            return model, None
        allowed = ", ".join(sorted(SUPPORTED_COMPUTER_USE_MODELS))
        return None, f"Unsupported model '{model}'. Supported models: {allowed}"

    @staticmethod
    def _parse_excluded_predefined_functions(raw_value: Any) -> list[str]:
        if isinstance(raw_value, str):
            return [item.strip() for item in raw_value.split(",") if item.strip()]
        if isinstance(raw_value, list):
            return [str(item).strip() for item in raw_value if str(item).strip()]
        return list(DEFAULT_EXCLUDED_PREDEFINED_FUNCTIONS)

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
        context: HandlerContext | None = None,
    ) -> str:
        """
        Gemini Computer Use 에이전트 루프 실행 (BaseHandler 인터페이스)

        Args:
            provider: 도구 프로바이더 설정
            args: 도구 인자 {goal, viewport_id, model, max_steps, resolution}
            manual: UTCP 매뉴얼
            context: HandlerContext (db, user_id, extras 등)

        Returns:
            최종 결과 문자열
        """
        # args에서 파라미터 추출
        goal = args.get("goal", "")
        if not goal:
            return "[Gemini Computer Use] Error: 'goal' is required"

        viewport_id = args.get("viewport_id", "default")
        max_steps = int(args.get("max_steps", 20))
        resolution = args.get("resolution", "1440x900")
        model, model_error = self._resolve_computer_use_model(args.get("model"))
        if model_error:
            return f"[Gemini Computer Use] Error: {model_error}"
        excluded_functions = self._parse_excluded_predefined_functions(args.get("excluded_predefined_functions"))
        # context에서 user_id 추출
        user_id = None
        if context and context.user_id:
            user_id = context.user_id

        # context에서 extras 추출
        log_step = lambda step, data: logger.info(f"[{step}] {data}")

        if context and context.extras:
            if context.extras.get("log_step"):
                log_step = context.extras.get("log_step")

        return await self._execute_agent_loop(
            goal=goal,
            viewport_id=viewport_id,
            max_steps=max_steps,
            log_step=log_step,
            resolution=resolution,
            user_id=user_id,
            model=model or DEFAULT_COMPUTER_USE_MODEL,
            excluded_predefined_functions=excluded_functions,
        )

    async def _execute_agent_loop(
        self,
        goal: str,
        viewport_id: str,
        max_steps: int,
        log_step,
        resolution: str = "1440x900",
        user_id: str | None = None,
        model: str = DEFAULT_COMPUTER_USE_MODEL,
        excluded_predefined_functions: list[str] | None = None,
    ) -> str:
        """
        실제 Gemini Computer Use 에이전트 루프 실행

        Args:
            goal: 달성할 목표
            viewport_id: Electron 브라우저 viewport ID
            max_steps: 최대 반복 횟수
            log_step: 로깅 콜백
            resolution: 스크린샷 해상도 (기본값: 1440x900)

        Returns:
            최종 결과 문자열
        """
        # resolution 파싱
        try:
            res_parts = resolution.split("x")
            self.target_width = int(res_parts[0])
            self.target_height = int(res_parts[1])
        except (ValueError, IndexError):
            logger.warning(f"[Gemini Computer Use] Invalid resolution '{resolution}', using defaults")
            self.target_width = SCREEN_WIDTH
            self.target_height = SCREEN_HEIGHT

        log_step(
            "start",
            {
                "goal": goal,
                "viewport_id": viewport_id,
                "max_steps": max_steps,
                "resolution": f"{self.target_width}x{self.target_height}",
            },
        )

        # Viewport 연결 확인 및 복구 (Unified Logic)
        self.viewport_id = await self._ensure_viewport_connection(viewport_id, user_id)

        if not self.viewport_id:
            return "[Gemini Computer Use] Failed to connect to any browser viewport."

        # Gemini 클라이언트 초기화
        self.client = genai.Client()

        # Computer Use 모델 (공식 지원 모델만 허용)
        computer_use_model = model
        logger.info(f"[Gemini Computer Use] Using model: {computer_use_model}")

        # GenerateContentConfig 설정
        config = types.GenerateContentConfig(
            tools=[
                types.Tool(
                    computer_use=types.ComputerUse(
                        environment=types.Environment.ENVIRONMENT_BROWSER,
                        excluded_predefined_functions=excluded_predefined_functions
                        or list(DEFAULT_EXCLUDED_PREDEFINED_FUNCTIONS),
                    )
                )
            ],
            thinking_config=types.ThinkingConfig(include_thoughts=True),
        )

        try:
            log_step("browser_connected", {"viewport_id": viewport_id, "message": "Using Electron embedded browser"})

            # 초기 스크린샷 획득
            log_step("get_initial_state", {"message": "Requesting initial browser state"})

            try:
                state_resp = await viewport_action(
                    self.viewport_id, "screenshot", _context={"user_id": user_id} if user_id else None
                )
                if not state_resp.get("success"):
                    return f"Failed to get browser state: {state_resp.get('error', 'Unknown error')}"

                # state 형식 정규화 (viewport_action 결과는 보통 {"success": True, "data": ...} 또는 바로 결과)
                # 여기서는 API 응답 구조에 따라 조정 필요
                # viewport_action은 result를 직접 반환하므로:
                state = state_resp

            except Exception as e:
                return f"Failed to call viewport API: {e}"

            # Viewport 크기
            screen_width = state.get("width", self.target_width)
            screen_height = state.get("height", self.target_height)

            logger.info(f"[Gemini Computer Use] Viewport: {screen_width}x{screen_height}")

            # 초기 컨텐츠 구성
            initial_screenshot = self._extract_screenshot_bytes(state)

            # 시스템 프롬프트 - 간결하게
            system_prompt = f"""You are a browser automation agent.

**GOAL:** {goal}

**INSTRUCTIONS:**
- Analyze the screenshot carefully
- Use precise coordinates for clicks and typing
- Complete the task step by step
- This browser preserves user login sessions
"""

            contents = [
                Content(
                    role="user",
                    parts=[Part(text=system_prompt), Part.from_bytes(data=initial_screenshot, mime_type="image/png")],
                )
            ]

            iteration = 0
            task_completed = False
            final_result = ""
            actions_performed = 0

            while iteration < max_steps and not task_completed:
                iteration += 1
                log_step("iteration_start", {"iteration": iteration, "max_steps": max_steps})

                # Gemini API 호출
                log_step("llm_call", {"model": computer_use_model, "turn": iteration})

                try:
                    response = await asyncio.to_thread(
                        self.client.models.generate_content,
                        model=computer_use_model,
                        contents=contents,
                        config=config,
                    )
                except Exception as e:
                    log_step("llm_error", {"error": str(e)})
                    return f"Gemini API call failed: {str(e)}"

                # 응답 처리
                if not response.candidates:
                    error_info = {
                        "error": "No candidates in response",
                        "prompt_feedback": str(getattr(response, "prompt_feedback", None)),
                        "usage_metadata": str(getattr(response, "usage_metadata", None)),
                    }
                    logger.error(f"[Gemini Computer Use] No candidates: {error_info}")
                    log_step("llm_error", error_info)
                    return f"Gemini API returned no candidates. Feedback: {error_info.get('prompt_feedback')}"

                candidate = response.candidates[0]
                if not candidate.content:
                    log_step("llm_error", {"error": "No content in candidate"})
                    return "Gemini API returned empty content"

                contents.append(candidate.content)

                # Function call 확인
                function_calls = []
                text_response = ""

                parts = candidate.content.parts or []
                for part in parts:
                    if hasattr(part, "function_call") and part.function_call:
                        function_calls.append(part.function_call)
                    if hasattr(part, "text") and part.text:
                        text_response += part.text

                log_step(
                    "llm_response",
                    {
                        "has_function_calls": len(function_calls) > 0,
                        "text": text_response[:200] if text_response else "",
                    },
                )

                # Function call이 없으면 작업 완료
                if not function_calls:
                    task_completed = True
                    final_result = text_response if text_response else "Task completed"
                    break

                # 각 액션 실행
                results = []
                blocked_by_safety = False
                for fc in function_calls:
                    action_name = fc.name
                    action_args = dict(fc.args) if fc.args else {}

                    log_step("tool_call", {"tool": action_name, "args": action_args})

                    # Safety decision 확인
                    if "safety_decision" in action_args:
                        safety = action_args.pop("safety_decision")
                        decision = safety.get("decision", "")
                        if decision == "require_confirmation":
                            explanation = safety.get("explanation", "")
                            log_step("safety_confirmation_required", {"tool": action_name, "explanation": explanation})
                            blocked_by_safety = True
                            final_result = (
                                "[Gemini Computer Use] Action requires user confirmation. "
                                f"tool={action_name}, explanation={explanation}"
                            )
                            break

                    if blocked_by_safety:
                        break

                    # 액션 실행 (Viewport API 사용)
                    result = await self._execute_action_electron(
                        action_name, action_args, screen_width, screen_height, user_id=user_id
                    )

                    if result is None:
                        result = {"success": False, "error": "Action returned None"}

                    log_step("tool_result", {"tool": action_name, "success": result.get("success", False)})

                    results.append((action_name, result))
                    actions_performed += 1

                if blocked_by_safety:
                    task_completed = True
                    break

                # 무조건 긴 대기 대신 짧게 기다린 뒤 로딩 상태를 polling한다.
                await asyncio.sleep(0.5)

                # 로딩 상태 확인 (Smart Wait)
                for _ in range(5):  # Max 2.5 sec extra wait
                    try:
                        state_resp = await viewport_action(
                            self.viewport_id, "get_state", _context={"user_id": user_id} if user_id else None
                        )
                        if state_resp.get("success") and state_resp.get("data"):
                            is_loading = state_resp["data"].get("isLoading", False)
                            if not is_loading:
                                break  # 로딩 끝났으면 조기 탈출
                    except Exception:
                        pass
                    await asyncio.sleep(0.5)

                state = None
                screenshot_bytes = None
                current_url = ""
                state_error = None

                try:
                    state_resp = await viewport_action(
                        self.viewport_id, "screenshot", _context={"user_id": user_id} if user_id else None
                    )
                    if not state_resp.get("success"):
                        state_error = state_resp.get("error", "Unknown error")
                        log_step("state_error", {"error": state_error})
                    else:
                        state = state_resp
                except Exception as e:
                    state_error = f"API Error: {e}"
                    log_step("state_error", {"error": state_error})
                else:
                    screenshot_bytes = self._extract_screenshot_bytes(state)
                    current_url = state.get("url", "")

                if screenshot_bytes:
                    size_kb = len(screenshot_bytes) / 1024
                    if size_kb > 1024:
                        logger.warning(f"[Gemini Computer Use] Screenshot too large: {size_kb:.1f}KB")
                    else:
                        _log_screenshot_metadata(size_kb, current_url)
                else:
                    logger.warning(f"[Gemini Computer Use] No screenshot available, error: {state_error}")

                function_responses = []
                for name, result in results:
                    response_data = {"url": current_url}
                    if result:
                        response_data.update(result)
                    if state_error:
                        response_data["state_error"] = state_error

                    if screenshot_bytes:
                        function_responses.append(
                            types.FunctionResponse(
                                name=name,
                                response=response_data,
                                parts=[
                                    types.FunctionResponsePart(
                                        inline_data=types.FunctionResponseBlob(
                                            mime_type="image/png", data=screenshot_bytes
                                        )
                                    )
                                ],
                            )
                        )
                    else:
                        function_responses.append(types.FunctionResponse(name=name, response=response_data))

                contents.append(Content(role="user", parts=[Part(function_response=fr) for fr in function_responses]))

                # History 제한
                MAX_HISTORY_LENGTH = 15
                if len(contents) > MAX_HISTORY_LENGTH:
                    initial_prompt = contents[0]
                    recent_messages = contents[-(MAX_HISTORY_LENGTH - 1) :]
                    contents = [initial_prompt] + recent_messages
                    logger.warning(f"[Gemini Computer Use] History trimmed to {len(contents)} messages")

            if not task_completed:
                final_result = f"Maximum iterations ({max_steps}) reached. Task may be incomplete."

            log_step(
                "complete", {"result": final_result, "total_steps": iteration, "actions_performed": actions_performed}
            )

            return final_result

        except Exception as e:
            logger.error(f"[Gemini Computer Use] Error: {e}", exc_info=True)
            return f"[Gemini Computer Use] Error: {str(e)}"

    def _extract_screenshot_bytes(self, state: dict[str, Any]) -> bytes:
        """스크린샷 데이터를 bytes로 추출"""
        screenshot = state.get("screenshot", "")

        # data:image/png;base64, 접두사 제거
        if screenshot.startswith("data:"):
            screenshot = screenshot.split(",", 1)[1]

        return base64.b64decode(screenshot)

    async def _execute_action_electron(
        self, action_name: str, args: dict[str, Any], screen_width: int, screen_height: int, user_id: str | None = None
    ) -> dict[str, Any]:
        """Viewport API를 사용하여 액션 실행"""
        try:
            if not self.viewport_id:
                return {"success": False, "error": "Viewport ID not initialized"}

            # Keep model arguments immutable for audit/recovery and later calls.
            args = dict(args)
            # Gemini 좌표 (0-999) → 픽셀 좌표 변환
            if "x" in args:
                args["x"] = int(args["x"] / 1000 * screen_width)
            if "y" in args:
                args["y"] = int(args["y"] / 1000 * screen_height)

            # Viewport Action 실행 헬퍼
            async def run_v_action(act: str, p: dict = None):
                p = p or {}
                return await viewport_action(
                    self.viewport_id, act, p, _context={"user_id": user_id} if user_id else None
                )

            if action_name == "open_web_browser":
                return {"success": True}

            elif action_name == "click_at":
                # click action
                return await run_v_action("click", {"x": args["x"], "y": args["y"]})

            elif action_name == "double_click_at":
                return await run_v_action("double_click", {"x": args["x"], "y": args["y"]})

            elif action_name == "type_text":
                return await run_v_action("type", {"text": args.get("text", "")})

            elif action_name == "type_text_at":
                # 먼저 클릭 후 텍스트 입력 (Composite Action)
                click_result = await run_v_action("click", {"x": args["x"], "y": args["y"]})
                if not click_result.get("success", False):
                    return click_result
                await asyncio.sleep(0.1)
                clear_before_typing = bool(args.get("clear_before_typing", True))
                if clear_before_typing:
                    select_result = await run_v_action("key_combination", {"keys": "Control+A"})
                    if not select_result.get("success", False):
                        return select_result
                    clear_result = await run_v_action("key", {"key": "Backspace"})
                    if not clear_result.get("success", False):
                        return clear_result

                type_result = await run_v_action("type", {"text": args.get("text", "")})
                if not type_result.get("success", False):
                    return type_result

                if bool(args.get("press_enter", True)):
                    enter_result = await run_v_action("key", {"key": "Enter"})
                    if not enter_result.get("success", False):
                        return enter_result

                return type_result

            elif action_name == "press_key":
                key = args.get("key", "")
                modifiers = args.get("modifiers", [])
                return await run_v_action("key", {"key": key, "modifiers": modifiers})

            elif action_name == "scroll_document":
                direction = args.get("direction", "down")
                delta_y = 300 if direction == "down" else -300
                return await run_v_action("scroll", {"deltaX": 0, "deltaY": delta_y})

            elif action_name == "scroll_at":
                magnitude = args.get("magnitude", 800)
                pixel_amount = int(magnitude / 1000 * screen_height)
                direction = args.get("direction", "down")
                delta_y = pixel_amount if direction == "down" else -pixel_amount
                # scroll_at usually implies scrolling AT a position, but basic scroll is often global or focused.
                # If the API supports x,y for scroll, we should pass it.
                # Assuming simple scroll for now.
                return await run_v_action(
                    "scroll", {"deltaX": 0, "deltaY": delta_y, "x": args.get("x"), "y": args.get("y")}
                )

            elif action_name == "navigate":
                url = args.get("url", "")
                return await run_v_action("navigate", {"url": url})

            elif action_name == "go_back":
                return await run_v_action("go_back")

            elif action_name == "go_forward":
                return await run_v_action("go_forward")

            elif action_name == "key_combination":
                # composite key press
                keys = args.get("keys", "")
                return await run_v_action("key_combination", {"keys": keys})

            elif action_name == "wait_5_seconds":
                await asyncio.sleep(5)
                return {"success": True}

            elif action_name == "search":
                return await run_v_action("navigate", {"url": "https://www.google.com"})

            elif action_name == "drag_and_drop":
                return {"success": False, "error": "drag_and_drop not supported"}

            else:
                logger.warning(f"[Gemini Computer Use] Unknown action: {action_name}")
                return {"success": False, "error": f"Unknown action: {action_name}"}

        except Exception as e:
            logger.error(f"[Gemini Computer Use] Action execution failed: {e}")
            return {"success": False, "error": str(e)}

    async def _ensure_viewport_connection(self, requested_id: str, user_id: str | None) -> str | None:
        """
        Viewport 연결 보장 (Unified Discovery Strategy)

        1. ID Alias 처리 (default -> browser_default)
        2. 통합 세션 검색 (Authenticated + Anonymous)
        3. 우선순위 기반 선택 (Exact Match -> Connected -> Owner -> Recent)
        4. 필요시 생성
        """
        # 1. Alias Handling
        target_ids = {requested_id}
        if requested_id == "default":
            target_ids.add("browser_default")

        logger.info(f"[Gemini Computer Use] Ensuring connection. Targets={target_ids}, User={user_id}")

        # 2. Unified Session Discovery via BrowserAuthorityService
        authority = BrowserAuthorityService()
        candidates: list[dict[str, Any]] = []

        if user_id:
            candidates.extend(await authority.discover_sessions(user_id=user_id))

        anon_candidates = await authority.discover_sessions()
        known_ids = {str(s.get("session_id")) for s in candidates}
        for session in anon_candidates:
            session_id = str(session.get("session_id") or "")
            if session_id and session_id not in known_ids:
                candidates.append(session)

        if not candidates:
            logger.info("[Gemini Computer Use] No sessions found. Creating new.")
            return await self._create_new_viewport(user_id)

        best_session = authority.select_session_candidate(
            candidates,
            requested_ids=target_ids,
            preferred_user_id=user_id,
        )
        if best_session:
            sid = str(best_session.get("viewport_id") or best_session.get("session_id") or "")
            logger.info(f"[Gemini Computer Use] Selected best session: {sid}")
            if sid:
                return sid

        fallback = candidates[-1]
        return str(fallback.get("viewport_id") or fallback.get("session_id") or "") or None

    async def _create_new_viewport(self, user_id: str | None) -> str | None:
        """새 뷰포트 생성 및 초기화 대기"""
        try:
            target_user_id = user_id
            if not target_user_id:
                if hasattr(self.user, "id"):
                    target_user_id = self.user.id
                elif isinstance(self.user, (str, int)):
                    target_user_id = self.user

            new_viewport = await create_viewport(
                slot_type="chromium_browser",
                config={"url": "about:blank"},
                _context={"user_id": target_user_id} if target_user_id else None,
            )

            if not new_viewport.get("success"):
                logger.error(f"[Gemini Computer Use] Creation failed: {new_viewport.get('error')}")
                return None

            vid = new_viewport["session_id"]

            # Wait for connection (warm-up)
            # Just a brief wait, actual connection check happens in main loop
            await asyncio.sleep(2.0)

            return vid
        except Exception as e:
            logger.error(f"[Gemini Computer Use] Create exception: {e}")
            return None

    def format_result(self, result: str, goal: str, execution_log: list) -> str:
        """결과를 포맷팅"""
        actions_count = sum(1 for log in execution_log if log.get("step") == "tool_call")
        errors = [log for log in execution_log if "error" in str(log.get("data", {}))]

        output = f"""## Browser Agent Execution Complete

**Goal**: {goal}

**Result**: {result}

**Execution Summary**
- Total steps: {len(execution_log)}
- Actions performed: {actions_count}
- Errors: {len(errors)}

**Action Log**
"""
        for log in execution_log:
            if log.get("step") in ["tool_call", "tool_result", "complete"]:
                output += f"[{log.get('step_number', '?')}] {log['step']}: {json.dumps(log.get('data', {}), ensure_ascii=False)[:100]}\n"

        return output
