"""
Tool Rescue Module

Standard Protocol Violation Handling System.
LLM이 표준 도구 호출(Native Tool Call) 프로토콜을 지키지 않고,
텍스트(XML, Markdown, Pseudo-code) 형태로 도구 사용 의도를 보였을 때 
이를 감지하여 표준 형식으로 구조화(Rescue/Fallback)합니다.

Architecture Note:
    이 모듈은 "견고성 원칙(Robustness Principle)"을 구현합니다.
    - System: "Native Tool Call을 사용하라" (엄격한 정의)
    - Reality: 모델 오작동, 프롬프트 누수 등으로 텍스트 출력 발생
    - Rescue: 이를 에러로 처리하지 않고 의도를 파악하여 실행 (유연한 수용)
"""

import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)


def rescue_tool_calls(text: str) -> tuple[list[dict[str, Any]], str]:
    """
    텍스트에서 비표준 도구 호출 패턴을 찾아 표준 형식으로 변환합니다.
    
    Args:
        text (str): LLM이 생성한 텍스트 응답
        
    Returns:
        tuple: (rescued_tool_calls, cleaned_text)
            - rescued_tool_calls: 표준화된 도구 호출 리스트 [{'name': '...', 'args': {...}}]
            - cleaned_text: 도구 호출 구문이 제거된 텍스트 (사용자에게 보여질 내용)
    """
    if not text:
        return [], text

    rescued_calls = []
    cleaned_text = text

    # =========================================================================
    # Strategy 1: XML Tag Style
    # Pattern: <function=tool_name>{"arg": "value"}</function>
    # Common behavior in Anthropic models or when system prompts leak XML examples.
    # =========================================================================
    xml_pattern = r"<function=(?P<name>\w+)>(?P<args>.*?)</function>"
    
    # finditer로 찾아서 처리 (여러 개일 수 있음)
    matches = list(re.finditer(xml_pattern, text, re.DOTALL))
    
    if matches:
        # 역순으로 치환해야 인덱스가 안 꼬임
        for match in reversed(matches):
            name = match.group("name")
            args_str = match.group("args").strip()
            
            try:
                # 1. JSON Argument Check
                args = {}
                if args_str:
                    # 가끔 JSON 마크다운으로 감싸는 경우 처리 (```json ... ```)
                    args_str_clean = re.sub(r"^```(json)?|```$", "", args_str.strip()).strip()
                    args = json.loads(args_str_clean)
                
                rescued_calls.append({
                    "name": name, 
                    "args": args,
                    "id": f"rescued_{name}_{hash(args_str)}" # 임시 ID 생성
                })
                
                # 텍스트에서 해당 부분 제거 (UI에 코드 노출 방지)
                start, end = match.span()
                cleaned_text = cleaned_text[:start] + cleaned_text[end:]
                
            except json.JSONDecodeError:
                logger.warning(f"[ToolRescue] ❌ Failed to parse JSON args for XML function '{name}'. Ignoring.")
                # 파싱 실패 시 텍스트 유지 (사용자가 직접 보게 함)
                continue

    if rescued_calls:
        # 순서 복원 (finditer는 앞에서부터 찾지만, append는 뒤에 됨? 아니 finditer 순서대로임)
        # 위에서 reversed로 처리했으므로 rescued_calls도 역순으로 들어감 -> 다시 뒤집어야 함
        rescued_calls.reverse()
        
        logger.warning(
            f"[ToolRescue] 🛡️ Rescued {len(rescued_calls)} tool calls from non-standard XML format. "
            f"Names: {[c['name'] for c in rescued_calls]}"
        )
        return rescued_calls, cleaned_text.strip()

    # =========================================================================
    # Strategy 2: Python Script Block (Advanced)
    # Pattern: ```python\ntool.name(arg=...)\n```
    # (추후 구현: 파이썬 AST 파싱 필요. 너무 위험하므로 일단 패스)
    # =========================================================================

    return [], text
