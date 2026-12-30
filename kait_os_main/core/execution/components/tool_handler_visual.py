from __future__ import annotations

from typing import Any

VISUAL_HEAVY_TEXT_KEYS = {"code", "content", "styles", "search", "replace"}

_VISUAL_RESULT_PUBLIC_KEYS = frozenset({"status", "success", "warnings", "error"})


def compact_visual_args_for_event(
    args: dict[str, Any],
    *,
    max_inline_chars: int = 240,
) -> dict[str, Any]:
    """tool_call/tool_result 이벤트 전송용 인자 경량화."""
    compact: dict[str, Any] = {}
    for key, value in (args or {}).items():
        if isinstance(value, str):
            key_lower = key.lower()
            if key_lower in VISUAL_HEAVY_TEXT_KEYS or len(value) > max_inline_chars:
                compact[key] = f"[omitted {key} ({len(value)} chars)]"
                compact[f"{key}_length"] = len(value)
                continue
        compact[key] = value
    return compact


def compact_visual_result_for_tool_result(result: dict[str, Any]) -> dict[str, Any]:
    """app/artifact 도구 결과에서 AI-facing compact payload 생성."""
    compact: dict[str, Any] = {}

    for key, value in result.items():
        if key == "__visual_block__":
            continue

        if result.get("status") == "rendered" and key not in _VISUAL_RESULT_PUBLIC_KEYS:
            continue

        if isinstance(value, str) and key.lower() in VISUAL_HEAVY_TEXT_KEYS:
            if key.lower() == "code":
                compact[key] = value
                continue
            compact[key] = f"[omitted {key} ({len(value)} chars)]"
            compact[f"{key}_length"] = len(value)
            continue

        compact[key] = value

    return compact


def build_artifact_metadata_for_event(
    result: dict[str, Any],
    visual_block: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    tool_result.event_data['artifact_data'] 생성용 메타데이터.
    프론트엔드 렌더링에 필요한 content/styles를 포함한다.
    """
    source = visual_block if isinstance(visual_block, dict) else {}
    artifact: dict[str, Any] = {
        "viewport_id": source.get("viewport_id") or result.get("viewport_id"),
        "artifact_type": source.get("artifact_type") or result.get("artifact_type") or result.get("type"),
        "title": source.get("title") or result.get("title"),
        "action": source.get("action"),
        "version": source.get("version") or result.get("version"),
        "app_id": result.get("app_id") or result.get("identifier"),
        "language": source.get("language") or result.get("language"),
    }

    content = source.get("content")
    if not isinstance(content, str):
        content = result.get("content") or result.get("code")
    if isinstance(content, str):
        artifact["content"] = content
        artifact["content_length"] = len(content)

    styles = source.get("styles")
    if not isinstance(styles, str):
        styles = result.get("styles")
    if isinstance(styles, str):
        artifact["styles"] = styles
        artifact["styles_length"] = len(styles)

    return artifact
