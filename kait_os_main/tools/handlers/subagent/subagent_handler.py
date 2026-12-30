# 파일명: tools/handlers/subagent_handler.py
"""
Subagent Handler for KAIT

서브에이전트 = 완전한 임시 세션 + goal 수행

사용 방식:
1. 도구 JSON에 system_prompt 정의 → 해당 역할로 임시 세션 실행
2. ai_instance_id 지정 → 기존 AI 설정(system_prompt, model, tools) 로드

재귀 도구 호출은 tool_executor를 통해 자연스럽게 처리됨.
"""

import json
import logging
import os
from typing import Any
from uuid import UUID

from kait_os_main.core.common.enums import ProcessorType
from kait_os_main.core.common.content import ensure_ucf, extract_text
from kait_os_main.core.llm_direct import DirectLLM, Message

from ..base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)


class SubagentHandler(BaseHandler):
    """
    서브에이전트 핸들러

    완전한 임시 세션에서 goal을 수행하는 자율 에이전트.
    """

    # HandlerRegistry 등록 정보
    PROVIDER_TYPES = {"subagent"}
    CATEGORY = "complex"  # tool_executor 등 외부 의존성 필요
    REQUIRED_EXTRAS = {"tool_executor"}

    def __init__(self, timeout_seconds: int = 300, db=None, user=None, tool_executor=None, api_key_manager=None):
        self.timeout_seconds = timeout_seconds
        self.db = db
        self.user = user
        self.tool_executor = tool_executor
        self.api_key_manager = api_key_manager

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
        context: HandlerContext | None = None,
    ) -> str:
        """서브에이전트 실행"""
        # HandlerContext에서 의존성 추출
        if context:
            self.db = context.db or self.db
            self.user = context.user or self.user
            if context.extras:
                self.tool_executor = context.extras.get("tool_executor") or self.tool_executor
                self.api_key_manager = context.extras.get("api_key_manager") or self.api_key_manager

        goal = args.get("goal", "").strip()
        if not goal:
            return "[Subagent Error] 'goal' parameter is required"

        # 설정 로드
        config = await self._load_config(provider, args)
        if isinstance(config, str):
            return config

        try:
            return await self._run_agent_loop(goal, config)
        except Exception as e:
            logger.error(f"[Subagent] Error: {e}", exc_info=True)
            return f"[Subagent Error] {str(e)}"

    async def _load_config(self, provider: dict[str, Any], args: dict[str, Any]) -> dict[str, Any] | str:
        """설정 로드: ai_instance_id 또는 직접 설정"""
        ai_instance_id = args.get("ai_instance_id") or provider.get("ai_instance_id")

        if ai_instance_id:
            return await self._load_from_ai_instance(ai_instance_id)

        return {
            "provider": args.get("provider", provider.get("provider", "openai")),
            "model": args.get("model", provider.get("model", "gpt-4o")),
            "system_prompt": args.get("system_prompt", provider.get("system_prompt", "")),
            "tools": args.get("tools", provider.get("tools", [])),
            "max_steps": args.get("max_steps", 30),
        }

    async def _load_from_ai_instance(self, ai_instance_id: str) -> dict[str, Any] | str:
        """AI Instance에서 설정 로드"""
        if not self.db:
            return "[Subagent Error] Database connection required for ai_instance_id"

        try:
            from kait_os_main.crud.ai import crud_cognitive_architecture

            uuid_id = UUID(ai_instance_id) if isinstance(ai_instance_id, str) else ai_instance_id
            data = await crud_cognitive_architecture.get_ai_instance_with_processors(self.db, uuid_id)

            if not data:
                return f"[Subagent Error] AI Instance not found: {ai_instance_id}"

            ai_instance = data["ai_instance"]
            processors = data["processors"]

            # LLM 프로세서에서 설정 추출
            llm_config = {"provider": "openai", "model": "gpt-4o"}
            system_prompts = []
            all_tools = []

            for proc in processors:
                config = proc.config or {}
                # DSL: ProcessorType Enum 값으로 비교
                if proc.processor_type == ProcessorType.LLM.value:
                    llm_config = {"provider": config.get("provider", "openai"), "model": config.get("model", "gpt-4o")}
                    if config.get("system_prompt"):
                        system_prompts.append(config["system_prompt"])
                if proc.allowed_tools:
                    all_tools.extend(proc.allowed_tools)

            return {
                **llm_config,
                "system_prompt": "\n\n".join(system_prompts),
                "tools": list(set(all_tools)),
                "max_steps": 30,
                "ai_instance_name": ai_instance.name,
            }
        except Exception as e:
            logger.error(f"[Subagent] Failed to load AI Instance: {e}")
            return f"[Subagent Error] Failed to load AI Instance: {str(e)}"

    async def _run_agent_loop(self, goal: str, config: dict[str, Any]) -> str:
        """에이전트 루프 실행"""
        # API 키
        api_key = await self._get_api_key(config["provider"])
        if not api_key:
            return f"API key not found for provider: {config['provider']}"

        # LLM 초기화
        llm = DirectLLM(provider=config["provider"], model=config["model"], api_key=api_key)

        # 도구 로드 및 바인딩
        tools = await self._load_tools(config.get("tools", []))
        if tools:
            llm.bind_tools(tools)

        # 시스템 프롬프트 구성
        system_prompt = self._build_system_prompt(goal, config.get("system_prompt", ""), tools)

        # 메시지 초기화 (임시 세션)
        messages = [Message.system(system_prompt), Message.user(f"Goal: {goal}")]

        # 에이전트 루프
        max_steps = config.get("max_steps", 30)

        for _ in range(max_steps):
            try:
                response = await llm.ainvoke(messages)
            except Exception as e:
                return f"LLM call failed: {str(e)}"

            text, tool_calls = self._parse_response(response)

            if text:
                messages.append(Message.assistant(text))

            # 도구 호출 없음 = 완료
            if not tool_calls:
                return text or "Task completed"

            # 도구 실행
            for tc in tool_calls:
                name = tc.get("name", "")
                tool_args = tc.get("tool_args", {})
                tool_id = tc.get("id", "")

                if name == "task_complete":
                    return tool_args.get("summary", "Task completed")

                result = await self._execute_tool(name, tool_args)
                messages.append(
                    Message(role="tool", content=ensure_ucf(result), tool_call_id=tool_id)
                )

        return f"Max steps ({max_steps}) reached"

    def _build_system_prompt(self, goal: str, custom_prompt: str, tools: list[dict]) -> str:
        """시스템 프롬프트 구성"""
        tool_names = ", ".join([t.get("name", "") for t in tools]) if tools else "None"

        base = f"""You are an autonomous subagent.

Goal: {goal}
Available tools: {tool_names}

- Use tools to accomplish the goal
- Call 'task_complete' with summary when done"""

        if custom_prompt:
            return f"{custom_prompt}\n\n{base}"
        return base

    async def _load_tools(self, tool_names: list[str]) -> list[dict[str, Any]]:
        """도구 스펙 로드"""
        tools = [
            {
                "name": "task_complete",
                "description": "Mark task complete with summary",
                "parameters": {
                    "type": "object",
                    "properties": {"summary": {"type": "string"}},
                    "required": ["summary"],
                },
            }
        ]

        if not tool_names or not self.tool_executor:
            return tools

        for name in tool_names:
            try:
                spec = await self.tool_executor.get_tool_spec(name)
                if spec:
                    tools.append(
                        {
                            "name": spec.get("name", ""),
                            "description": spec.get("description", ""),
                            "parameters": spec.get("inputs", {"type": "object", "properties": {}}),
                        }
                    )
            except Exception as e:
                logger.warning("[Subagent] Failed to load tool '%s': %s", name, e)

        return tools

    async def _execute_tool(self, tool_name: str, tool_args: dict[str, Any]) -> dict[str, Any]:
        """도구 실행 (tool_executor 통해 재귀 자연스럽게 처리)"""
        if not self.tool_executor:
            return {"error": "Tool executor not available"}

        try:
            result = await self.tool_executor.execute_tool_by_name(
                tool_name=tool_name, tool_args=tool_args, user=self.user, db=self.db
            )
            return {"result": result}
        except Exception as e:
            return {"error": str(e)}

    async def _get_api_key(self, provider: str) -> str | None:
        """API 키 획득"""
        if self.api_key_manager and self.user:
            try:
                key = await self.api_key_manager.get_key(user_id=self.user.id, provider=provider)
                if key:
                    return key
            except Exception as e:
                logger.warning("[Subagent] Failed to load API key for %s: %s", provider, e)

        env_map = {
            "openai": "OPENAI_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
            "google": "GOOGLE_API_KEY",
            "gemini": "GOOGLE_API_KEY",
        }
        return os.environ.get(env_map.get(provider.lower(), ""))

    def _parse_response(self, response: Any) -> tuple[str, list[dict]]:
        """LLM 응답 파싱"""
        text = ""
        tool_calls = []

        if hasattr(response, "content"):
            if isinstance(response.content, list):
                for part in response.content:
                    if isinstance(part, dict):
                        if part.get("type") == "text":
                            text += part.get("text", "")
                        elif part.get("type") == "tool_use":
                            tool_calls.append(
                                {
                                    "id": part.get("id", ""),
                                    "name": part.get("name", ""),
                                    "tool_args": part.get("input", {}),
                                }
                            )
                    elif hasattr(part, "text"):
                        text += part.text
                    elif hasattr(part, "type") and part.type == "tool_use":
                        tool_calls.append({"id": part.id, "name": part.name, "tool_args": part.input})
            else:
                try:
                    text = extract_text(ensure_ucf(response.content))
                except Exception:
                    text = ""

        if hasattr(response, "tool_calls") and response.tool_calls:
            for tc in response.tool_calls:
                if hasattr(tc, "function"):
                    tool_args = tc.function.arguments
                    if isinstance(tool_args, str):
                        tool_args = json.loads(tool_args)
                    tool_calls.append({"id": tc.id, "name": tc.function.name, "tool_args": tool_args})

        return text, tool_calls
