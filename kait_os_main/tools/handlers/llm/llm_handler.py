"""
LLM Handler for UTCP Tools
Stateless LLM calls for automation workflows
"""

import json
import logging
from typing import Any

from ..base import BaseHandler, HandlerContext

logger = logging.getLogger(__name__)


class LLMHandler(BaseHandler):
    """
    LLM 핸들러 - UTCP 도구용

    특징:
    - Stateless (대화 히스토리 없음)
    - Prompt template 기반
    - 빠른 응답 (no streaming)
    - 자동화 워크플로우에 최적화
    """

    # HandlerRegistry 등록 정보
    PROVIDER_TYPES = {"llm"}
    CATEGORY = "simple"

    def __init__(self, timeout_seconds: int = 60):
        self.timeout = timeout_seconds

    async def execute(
        self,
        provider: dict[str, Any],
        args: dict[str, Any],
        manual: dict[str, Any],
        context: HandlerContext | None = None,
    ) -> Any:
        """
        LLM 실행

        Args:
            provider: LLM 설정 (provider, model, api_key, temperature 등)
            args: 도구 인자 (input_text, question 등) - provider 설정도 포함 가능
            manual: UTCP 매뉴얼 (prompt_template 포함)

        Returns:
            LLM 응답 (텍스트 또는 파싱된 JSON)
        """
        # LLM 설정 추출 (args에서 우선, provider에서 fallback)
        # 이렇게 하면 tool_executor에서 특별한 처리 없이 바로 호출 가능
        provider_type = args.get("provider", provider.get("provider", "openai"))
        model_name = args.get("model", provider.get("model", "gpt-4o-mini"))
        api_key = args.get("api_key", provider.get("api_key"))
        temperature = args.get("temperature", provider.get("temperature", 0.7))
        max_tokens = args.get("max_tokens", provider.get("max_tokens", 1000))

        # Provider 설정 필드를 clean_args에서 제거 (LLM 호출에 전달되지 않도록)
        provider_fields = {"provider", "model", "api_key", "temperature", "max_tokens"}
        args = {k: v for k, v in args.items() if k not in provider_fields}

        # API 키 검증
        if not api_key:
            return f"[LLM Error] API key is required for provider '{provider_type}'. Please configure it in the tool settings."

        # 인자 추출
        input_text = args.get("input_text", "")
        input_data = args.get("data")
        question = args.get("question", "")

        # Prompt template 추출
        prompt_template = manual.get("prompt_template", {})
        system_template = prompt_template.get("system", "")
        user_template = prompt_template.get("user", "")

        # Input 준비 (data가 있으면 JSON으로 변환)
        if input_data is not None:
            if isinstance(input_data, (dict, list)):
                input_str = json.dumps(input_data, ensure_ascii=False, indent=2)
            else:
                input_str = str(input_data)
        else:
            input_str = input_text

        # Template 변수 치환
        variables = {
            "input": input_str,
            "input_text": input_text,
            "question": question,
            **args,  # 모든 args를 변수로 사용 가능
        }

        system_prompt = self._replace_template(system_template, variables)
        user_prompt = self._replace_template(user_template, variables)

        # LLM Direct 호출
        try:
            from kait_os_main.core.llm_direct import create_llm_client

            llm = create_llm_client(provider=provider_type, model=model_name, api_key=api_key, temperature=temperature)

            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})

            if user_prompt:
                messages.append({"role": "user", "content": user_prompt})
            elif input_str:
                # Template이 없으면 input을 직접 사용
                messages.append({"role": "user", "content": input_str})

            logger.info(f"[LLM Handler] Calling {provider_type}/{model_name}")
            logger.debug(f"[LLM Handler] Messages: {messages}")

            # 동기 호출 (자동화용)
            response = await llm.generate(messages=messages, max_tokens=max_tokens)

            result_text = response.get("content", "")

            logger.info(f"[LLM Handler] Generated {len(result_text)} chars")

            # JSON 파싱 시도 (outputs.type이 object/array인 경우)
            outputs = manual.get("outputs", {})
            output_type = outputs.get("type") if isinstance(outputs, dict) else None

            if output_type in ["object", "array"]:
                try:
                    # JSON 추출 (마크다운 코드 블록 처리)
                    json_text = self._extract_json(result_text)
                    parsed = json.loads(json_text)
                    logger.info("[LLM Handler] Parsed JSON output")
                    return parsed
                except (json.JSONDecodeError, ValueError) as e:
                    logger.warning(f"[LLM Handler] Failed to parse JSON: {e}")
                    # JSON 파싱 실패 시 텍스트 그대로 반환
                    return result_text

            return result_text

        except Exception as e:
            logger.error(f"[LLM Handler] Error: {e}", exc_info=True)
            return f"[LLM Error] {str(e)}"

    def _replace_template(self, template: str, variables: dict[str, Any]) -> str:
        """
        템플릿 변수 치환

        Example: "Hello {name}" + {"name": "World"} → "Hello World"
        """
        if not template:
            return ""

        result = template
        for key, value in variables.items():
            placeholder = "{" + key + "}"
            if placeholder in result:
                # 값이 dict/list면 JSON으로 변환
                if isinstance(value, (dict, list)):
                    value_str = json.dumps(value, ensure_ascii=False, indent=2)
                else:
                    value_str = str(value)
                result = result.replace(placeholder, value_str)

        return result

    def _extract_json(self, text: str) -> str:
        """
        텍스트에서 JSON 추출 (마크다운 코드 블록 처리)

        Handles:
        - Plain JSON: {"key": "value"}
        - Markdown: ```json\n{...}\n```
        - Markdown: ```\n{...}\n```
        """
        text = text.strip()

        # 마크다운 코드 블록 제거
        if text.startswith("```"):
            lines = text.split("\n")
            # 첫 줄 제거 (```json 또는 ```)
            lines = lines[1:]
            # 마지막 줄 제거 (```)
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()

        return text
