# Binding Logic Utilities
"""
Pure logic helpers for Binding AI.

This module intentionally avoids DB/session/transport dependencies.
"""

import json
from typing import Any

from kait_os_main.core.binding.prompts.assembler import assemble_system_prompt
from kait_os_main.core.binding.prompts.common.strategies import (
    get_generation_mode_instruction,
    normalize_generation_mode,
)
from kait_os_main.core.binding.request import BindingRequest
from kait_os_main.core.common.tool_result_normalizer import normalize_tool_result_value


def build_system_prompt(request: BindingRequest, mode: str) -> str:
    """
    모드에 따른 시스템 프롬프트 생성 (Rich Context 활용).
    """
    # 0. Generation Mode Strategy
    state = request.state or {}
    gen_mode = normalize_generation_mode(state.get("generationMode", "replace"))

    # 포커스 정보 생성
    focus_parts = []

    # 1. Page/File Context
    if state.get("title") or state.get("url"):
        page_info = f"Site: {state.get('title', 'Unknown')} ({state.get('url', '')})"
        focus_parts.append(page_info)
    elif state.get("file_path"):
        # File Viewport
        file_info = f"File: {state.get('file_path')}"
        focus_parts.append(file_info)

    # 2. Element Context
    fe = request.focus_element
    if fe or state.get("tagName"):
        tag_name = state.get("tagName") or (fe.element_type if fe else "unknown")
        elem_desc = f"Focused Element: <{tag_name} "

        # Attributes
        id_val = state.get("id") or (fe.element_id if fe else "")
        if id_val:
            elem_desc += f"id='{id_val}' "

        type_val = state.get("type") or (fe.attributes.get("type") if fe and fe.attributes else "")
        if type_val:
            elem_desc += f"type='{type_val}' "

        role_val = state.get("role") or (fe.attributes.get("role") if fe and fe.attributes else "")
        if role_val:
            elem_desc += f"role='{role_val}' "

        elem_desc += ">"
        focus_parts.append(elem_desc)

        # Extra attributes
        aria = state.get("ariaLabel") or (fe.attributes.get("aria-label") if fe and fe.attributes else "")
        if aria:
            focus_parts.append(f"ARIA Label: {aria}")

        placeholder = state.get("placeholder") or (fe.placeholder if fe else "")
        if placeholder:
            focus_parts.append(f"Placeholder: '{placeholder}'")

    # 3. Current Value (CRITICAL)
    current_val = state.get("value")
    if not current_val and fe:
        current_val = fe.current_value

    if current_val:
        focus_parts.append(f"Current Input Value:\n'{current_val}'")

    # 4. Nearby Context
    context_data = state.get("context", {})
    if isinstance(context_data, dict):
        if context_data.get("label"):
            focus_parts.append(f"Label: {context_data.get('label')}")
        if context_data.get("nearby"):
            focus_parts.append(f'Nearby Text: "{context_data.get("nearby")}"')

    focus_info = "\n".join(focus_parts)

    if not focus_info:
        focus_info = "(No context available. Ask user for clarification.)"

    # 0. Generation Mode Strategy
    # Note: state and gen_mode retrieved at start of function
    selection_text = state.get("selection")

    # Use modular strategy function
    mode_instruction = get_generation_mode_instruction(gen_mode, selection_text)

    # Use Assembler to combine base template with specialized rules
    return assemble_system_prompt(
        viewport_type=request.viewport_type,
        mode="ask" if gen_mode == "ask" and mode == "fill" else mode,
        focus_info=f"{mode_instruction}\n\n{focus_info}",
    )


def extract_response_payload(result: Any) -> Any:
    """Orchestrator 응답에서 바인딩 payload를 구조 그대로 추출."""
    if result is None:
        return ""
    if isinstance(result, str):
        return normalize_tool_result_value(result)
    if hasattr(result, "content"):
        content = getattr(result, "content", None)
        if content is not None:
            return normalize_tool_result_value(content)
    if hasattr(result, "data"):
        data = getattr(result, "data", None)
        if isinstance(data, dict):
            for key in ("payload", "final_response", "content", "text"):
                value = data.get(key)
                if value is not None:
                    return normalize_tool_result_value(value)
    if isinstance(result, dict):
        # SSE/event envelope compatibility
        event_name = str(result.get("event", "")).strip()
        data = result.get("data")
        if event_name in {"complete", "pipeline_end", "pipeline_complete"} and isinstance(data, dict):
            for key in ("payload", "final_response", "content", "text"):
                value = data.get(key)
                if value is not None:
                    return normalize_tool_result_value(value)

        for key in ("payload", "final_response", "content", "text"):
            value = result.get(key)
            if value is not None:
                return normalize_tool_result_value(value)
        return result
    if isinstance(result, list):
        return result
    return result


def detect_payload_type(payload: Any) -> str:
    """
    Payload 타입 자동 감지.
    """
    if isinstance(payload, (dict, list)):
        return "json"
    if not isinstance(payload, str):
        return "binary"

    payload_stripped = payload.strip()

    # JSON 감지
    if (payload_stripped.startswith("{") and payload_stripped.endswith("}")) or (
        payload_stripped.startswith("[") and payload_stripped.endswith("]")
    ):
        try:
            json.loads(payload_stripped)
            return "json"
        except json.JSONDecodeError:
            pass

    # 코드 감지 (간단한 휴리스틱)
    code_indicators = [
        "def ",
        "class ",
        "import ",
        "from ",  # Python
        "function ",
        "const ",
        "let ",
        "var ",  # JavaScript
        "```",  # Markdown code block
    ]
    for indicator in code_indicators:
        if indicator in payload:
            return "code"

    # URL 감지
    if payload_stripped.startswith(("http://", "https://", "www.")):
        return "text"  # URL도 text로 취급

    return "text"
