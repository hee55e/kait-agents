# 파일명: services/intent_parser.py
"""
Intent Parser Service

Phase 6: Natural Language Interface
자연어 요청을 구조화된 의도로 변환합니다.
"""

import json
import logging
from uuid import UUID

from kait_os_main.schemas.ai_creator import ParsedIntent

logger = logging.getLogger(__name__)


class IntentParser:
    """자연어 요청을 구조화된 의도로 변환"""

    SYSTEM_PROMPT = """당신은 AI 생성 요청을 분석하는 전문가입니다.

사용자의 자연어 요청을 다음 JSON 형식으로 변환하세요:

{
    "action": "create_ai" | "modify_ai" | "query_ai",
    "domain": "customer_support" | "sales" | "data_analysis" | "automation" | "content_generation" | "code_assistant" | "other",
    "capabilities": ["capability1", "capability2", ...],
    "constraints": {
        "response_time": "fast" | "normal" | "thorough",
        "complexity": "simple" | "medium" | "complex"
    },
    "keywords": ["key1", "key2", ...]
}

## 규칙

1. **action 분류:**
   - "create_ai": 새로운 AI 생성 요청 (예: "~만들어줘", "~생성해줘")
   - "modify_ai": 기존 AI 수정 요청 (예: "~수정해줘", "~개선해줘")
   - "query_ai": AI 정보 조회 (예: "~어떻게 동작해?", "~뭐가 있어?")

2. **domain 추출:**
   - 요청의 주요 도메인을 파악하세요
   - 명확하지 않으면 "other"

3. **capabilities 추출:**
   - 구체적인 기능 요구사항을 나열하세요
   - 예: ["intent_classification", "faq_response", "escalation"]

4. **constraints 추론:**
   - response_time: "빠르게", "즉시" → "fast", "꼼꼼하게" → "thorough", 기본 → "normal"
   - complexity: 단순 요청 → "simple", 다단계 → "medium", 복잡한 워크플로우 → "complex"

5. **keywords 추출:**
   - 주요 키워드를 한국어로 추출
   - 검색에 유용한 단어들

## 예시

입력: "고객 문의에 응대하고, FAQ면 자동응답하고, 복잡한 건 상담원에게 전달하는 AI 만들어줘"
출력:
```json
{
    "action": "create_ai",
    "domain": "customer_support",
    "capabilities": ["intent_classification", "faq_response", "escalation"],
    "constraints": {
        "response_time": "fast",
        "complexity": "medium"
    },
    "keywords": ["고객", "문의", "응대", "FAQ", "상담원", "자동응답", "전달"]
}
```

입력: "데이터를 분석하고 시각화하는 간단한 AI"
출력:
```json
{
    "action": "create_ai",
    "domain": "data_analysis",
    "capabilities": ["data_analysis", "visualization"],
    "constraints": {
        "response_time": "normal",
        "complexity": "simple"
    },
    "keywords": ["데이터", "분석", "시각화"]
}
```

반드시 유효한 JSON만 출력하세요.
"""

    def __init__(self):
        pass

    async def parse(self, user_request: str, user_id: UUID) -> ParsedIntent:
        """
        자연어 요청 파싱

        Args:
            user_request: 사용자의 자연어 요청
            user_id: 사용자 ID (컨텍스트용)

        Returns:
            ParsedIntent: 구조화된 의도

        Raises:
            ValueError: 파싱 실패 시
        """
        logger.info(f"[IntentParser] Parsing request for user {user_id}: {user_request[:100]}...")

        try:
            # 1. LLM 호출
            raw_intent = await self._call_llm(user_request)

            # 2. JSON 파싱
            intent_dict = self._parse_json(raw_intent)

            # 3. 검증 및 변환
            validated_intent = ParsedIntent(**intent_dict)

            logger.info(
                f"[IntentParser] Parsed intent: action={validated_intent.action}, "
                f"domain={validated_intent.domain}, capabilities={len(validated_intent.capabilities)}"
            )

            return validated_intent

        except Exception as e:
            logger.error(f"[IntentParser] Parsing failed: {e}", exc_info=True)
            # Fallback: 기본 의도 반환
            return self._create_fallback_intent(user_request)

    async def _call_llm(self, user_request: str) -> str:
        """LLM 호출"""
        import os

        from kait_os_main.core.llm_direct import DirectLLM

        # API 키 획득
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise ValueError("OPENAI_API_KEY not found in environment")

        # LLM 인스턴스 생성 (빠른 모델 사용)
        from kait_os_main.schemas.message import Message

        llm = DirectLLM(
            provider="openai",
            model="gpt-4o-mini",  # 빠르고 저렴한 모델
            api_key=api_key,
            temperature=0.3,  # 일관성 중시
        )

        # LLM 호출 (Message 객체로 변환)
        response = await llm.ainvoke([Message.system(self.SYSTEM_PROMPT), Message.user(user_request)])

        # 응답에서 content 추출 (multimodal format)
        if hasattr(response, "content"):
            content = response.content
            if isinstance(content, list):
                # Extract text from multimodal content
                text_parts = []
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "text":
                        text_parts.append(item.get("text", ""))
                return "\n".join(text_parts) if text_parts else ""
            if isinstance(content, str):
                return content
            if isinstance(content, (int, float, bool)):
                return json.dumps(content, ensure_ascii=False)
            if isinstance(content, (bytes, bytearray, memoryview)):
                return bytes(content).decode("utf-8", errors="replace")
            raise ValueError(
                f"Unsupported response.content type: {type(content).__name__}. "
                "Automatic string serialization is disabled."
            )
        elif isinstance(response, dict):
            if "content" in response:
                response_content = response.get("content")
                if isinstance(response_content, str):
                    return response_content
                if isinstance(response_content, list):
                    text_parts = [
                        item.get("text", "")
                        for item in response_content
                        if isinstance(item, dict) and item.get("type") == "text"
                    ]
                    return "\n".join(text_parts) if text_parts else ""
                if response_content is None:
                    return ""
                raise ValueError(
                    f"Unsupported response['content'] type: {type(response_content).__name__}. "
                    "Automatic string serialization is disabled."
                )
            return json.dumps(response, ensure_ascii=False)
        raise ValueError(
            f"Unsupported LLM response type: {type(response).__name__}. "
            "Automatic string serialization is disabled."
        )

    def _parse_json(self, raw_output: str) -> dict:
        """LLM 출력에서 JSON 추출"""
        import re

        # ```json ... ``` 블록 추출
        json_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw_output)
        if json_match:
            json_str = json_match.group(1)
        else:
            # 블록 없으면 전체를 JSON으로 시도
            json_str = raw_output

        # JSON 파싱
        json_str = json_str.strip()

        # { 시작점 찾기
        start_idx = json_str.find("{")
        if start_idx == -1:
            raise ValueError("No JSON object found in output")

        # } 끝점 찾기 (중첩 고려)
        depth = 0
        end_idx = start_idx
        for i, char in enumerate(json_str[start_idx:], start_idx):
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    end_idx = i
                    break

        json_str = json_str[start_idx : end_idx + 1]
        return json.loads(json_str)

    def _create_fallback_intent(self, user_request: str) -> ParsedIntent:
        """파싱 실패 시 폴백 의도 생성"""
        logger.warning("[IntentParser] Using fallback intent due to parsing failure")

        # 간단한 규칙 기반 파싱
        action = "create_ai"  # 기본값
        domain = "other"
        capabilities = []
        keywords = []

        # 키워드 기반 도메인 추론
        request_lower = user_request.lower()
        if any(word in request_lower for word in ["고객", "문의", "상담", "응대", "챗봇"]):
            domain = "customer_support"
        elif any(word in request_lower for word in ["판매", "세일즈", "영업"]):
            domain = "sales"
        elif any(word in request_lower for word in ["데이터", "분석", "통계"]):
            domain = "data_analysis"
        elif any(word in request_lower for word in ["자동화", "스크립트", "작업"]):
            domain = "automation"
        elif any(word in request_lower for word in ["글", "콘텐츠", "작성"]):
            domain = "content_generation"
        elif any(word in request_lower for word in ["코드", "프로그래밍", "개발"]):
            domain = "code_assistant"

        # 간단한 키워드 추출 (공백 기준)
        keywords = [word for word in user_request.split() if len(word) > 1][:10]

        return ParsedIntent(
            action=action,
            domain=domain,
            capabilities=capabilities,
            constraints={"response_time": "normal", "complexity": "simple"},
            keywords=keywords,
        )


async def parse_user_intent(user_request: str, user_id: UUID) -> ParsedIntent:
    """
    편의 함수: 사용자 의도 파싱

    Args:
        user_request: 사용자의 자연어 요청
        user_id: 사용자 ID

    Returns:
        ParsedIntent: 구조화된 의도
    """
    parser = IntentParser()
    return await parser.parse(user_request, user_id)
