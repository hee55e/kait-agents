"""
Tool Preview & Streaming Helpers

도구 실행 시 사전 이벤트 생성 및 미리보기 정보 구성

분리 이유:
- 순수 함수들로 독립적 테스트 가능
- run_recursion_loop() 복잡도 감소
- 스트리밍 관련 로직 중앙화
"""

from typing import Any
import logging

from kait_os_main.config.tool_output_type import (
    DEFAULT_TOOL_OUTPUT_TYPE,
    resolve_tool_output_type,
)

logger = logging.getLogger(__name__)

_APP_HEAVY_TEXT_KEYS = {"code", "content", "styles", "search", "replace"}


def _compact_tool_args_for_preview(
    tool_args: dict[str, Any],
    output_type: str,
    *,
    max_inline_chars: int = 240,
) -> dict[str, Any]:
    """
    SSE tool_call 미리보기용 인자 경량화.

    실제 도구 실행 인자(tool_args)는 변경하지 않고, 이벤트 전송용 payload만 축약한다.
    """
    if output_type not in ("app", "artifact"):
        return tool_args

    compact: dict[str, Any] = {}
    for key, value in tool_args.items():
        if isinstance(value, str):
            key_lower = key.lower()
            if key_lower in _APP_HEAVY_TEXT_KEYS or len(value) > max_inline_chars:
                compact[key] = f"[omitted {key} ({len(value)} chars)]"
                compact[f"{key}_length"] = len(value)
                continue
        compact[key] = value
    return compact


def build_tool_preview_info(
    output_type: str,
    tool_args: dict[str, Any],
    preview_hints: dict[str, Any],
) -> dict[str, Any] | None:
    """
    미디어 도구의 preview 정보를 구성합니다.
    
    Args:
        output_type: 도구 출력 타입 ("image", "video", "audio" 등)
        tool_args: 도구에 전달되는 인자
        preview_hints: UTCP metadata의 preview_hints
    
    Returns:
        preview 정보 딕셔너리 또는 None (미디어가 아닌 경우)
    
    Example:
        >>> build_tool_preview_info("image", {"size": "1024x768"}, {"dimensions_from_input": "size"})
        {"width": 1024, "height": 768}
    """
    if output_type not in ("image", "video", "audio"):
        return None
    
    preview: dict[str, Any] = {}
    
    # 1. 차원 정보 추출 (WxH 또는 W:H 비율)
    dim_input = preview_hints.get("dimensions_from_input")
    if dim_input and dim_input in tool_args:
        size_str = str(tool_args.get(dim_input, ""))
        
        if "x" in size_str:
            # "1024x768" 형식
            try:
                w, h = size_str.split("x")
                preview["width"] = int(w)
                preview["height"] = int(h)
            except ValueError:
                pass  # 파싱 실패 시 기본값 사용
        
        elif ":" in size_str:
            # "16:9" 비율 형식
            try:
                ratio_w, ratio_h = map(int, size_str.split(":"))
                default_dims = preview_hints.get("default_dimensions", {})
                base_size = max(
                    default_dims.get("width", 1024),
                    default_dims.get("height", 1024)
                )
                if ratio_w >= ratio_h:
                    preview["width"] = base_size
                    preview["height"] = int(base_size * ratio_h / ratio_w)
                else:
                    preview["height"] = base_size
                    preview["width"] = int(base_size * ratio_w / ratio_h)
            except (ValueError, ZeroDivisionError):
                pass  # 파싱 실패 시 기본값 사용
    
    # 2. 차원 정보가 없으면 기본값 사용
    if "width" not in preview and preview_hints.get("default_dimensions"):
        preview.update(preview_hints.get("default_dimensions", {}))
    
    # 3. 오디오/비디오 길이 정보
    dur_input = preview_hints.get("duration_from_input")
    if dur_input and dur_input in tool_args:
        try:
            preview["duration"] = int(tool_args.get(dur_input, 0))
        except (ValueError, TypeError):
            pass
    
    if "duration" not in preview and preview_hints.get("default_duration"):
        preview["duration"] = preview_hints.get("default_duration")
    
    # 4. 포맷 정보
    if preview_hints.get("format"):
        preview["format"] = preview_hints.get("format")
    
    return preview if preview else None


def build_pre_execution_tool_event(
    tool_call: dict[str, Any],
    processor_name: str,
    step: int,
    recursion_id: str,
    tool_metadata: dict[str, Any],
) -> dict[str, Any]:
    """
    도구 실행 전 프론트엔드에 전송할 이벤트를 구성합니다.
    
    Args:
        tool_call: LLM이 생성한 도구 호출 정보
        processor_name: 프로세서 이름
        step: 현재 스텝
        recursion_id: 재귀 ID
        tool_metadata: UTCP metadata
    
    Returns:
        SSE 이벤트로 전송할 딕셔너리
    """
    tool_name = tool_call.get("name", "")
    lookup_name = tool_call.get("original_name") or tool_name
    # Anthropic tool calls may carry the id under tool_use_id only.
    tool_id = tool_call.get("id") or tool_call.get("tool_call_id") or tool_call.get("tool_use_id") or ""
    tool_args = tool_call.get("args", {})
    
    output_type = resolve_tool_output_type(
        tool_metadata,
        action=tool_args.get("action") if isinstance(tool_args, dict) else None,
        fallback=DEFAULT_TOOL_OUTPUT_TYPE,
    )
    preview_hints = tool_metadata.get("preview_hints", {})
    timing_hints = tool_metadata.get("timing_hints", {})
    preview_args = _compact_tool_args_for_preview(tool_args, output_type)
    
    # Preview 정보 구성
    preview = build_tool_preview_info(output_type, tool_args, preview_hints)
    
    return {
        "event": "tool_call",
        "data": {
            "step": step,
            "processor_name": processor_name,
            "tool_name": tool_name,
            "original_name": lookup_name,
            "arguments": preview_args,
            "tool_args": preview_args,
            "tool_call_id": tool_id,
            "output_type": output_type,
            "preview": preview,
            "estimated_time_seconds": timing_hints.get("estimated_seconds"),
            "progress_trackable": timing_hints.get("show_progress_bar", False),
            "recursion_id": recursion_id,
        },
    }
