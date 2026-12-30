"""Unified helpers for resolving response_segments settings.

DSL 준비: capture_defaults는 manifest.json에서 읽어옵니다.
암묵적 if/elif 분기를 manifest 기반 명시적 설정으로 승격했습니다.
"""

from typing import Any

from kait_os_main.core.common.enums import ProcessorType, SegmentType
from kait_os_main.core.common.path_usage_observability import record_path_usage


# 캐시된 manifest capture_defaults (lazy load)
_MANIFEST_CACHE: dict[str, dict[str, bool]] = {}


def _get_manifest_capture_defaults(processor_type: str) -> dict[str, bool]:
    """manifest.json에서 capture_defaults를 읽어옵니다.

    DSL 준비: 암묵적 분기를 manifest 기반 명시적 설정으로 승격.
    """
    if processor_type in _MANIFEST_CACHE:
        return _MANIFEST_CACHE[processor_type]

    try:
        # Resolve path relative to this file to avoid importing execution layer
        # Architecture Rule: Common layer must not import Execution layer.
        # File: kait_os_main/core/common/response_segments.py
        # Target: kait_os_main/core/execution/processor_types/{type}/manifest.json
        import json
        from pathlib import Path
        
        current_dir = Path(__file__).parent 
        # ../execution/processor_types/
        processor_types_dir = current_dir.parent / "execution" / "processor_types"
        manifest_path = processor_types_dir / processor_type / "manifest.json"
        
        if manifest_path.exists():
             with open(manifest_path, "r", encoding="utf-8") as f:
                  data = json.load(f)
                  defaults = data.get("capture_defaults", {})
                  _MANIFEST_CACHE[processor_type] = defaults
                  return defaults
            
    except Exception as e:
        import logging

        logging.getLogger(__name__).debug(f"Manifest lookup failed for {processor_type}: {e}")

    # 폴백: manifest 없으면 빈 dict (모든 키가 True 기본값)
    _MANIFEST_CACHE[processor_type] = {}
    return {}


class ResponseSegmentsResolver:
    """Single source of truth for response_segments handling."""

    @staticmethod
    def _normalize_aliases(response_segments: dict[str, Any] | None) -> dict[str, Any]:
        """Normalize deprecated aliases to canonical response_segments keys.

        Canonical gate:
        - `content`: DB 저장 판정 단일 게이트
        - `tool`: Tool 호출/수집 단일 게이트

        Deprecated compatibility:
        - `persist` -> `content` (only when `content` is not explicitly set)
        - `tool_calls` -> `tool` (only when `tool` is not explicitly set)
        """
        if not isinstance(response_segments, dict):
            return {}

        normalized = dict(response_segments)

        # Deprecated alias migration (read-compat only)
        if normalized.get("content") is None and normalized.get("persist") is not None:
            record_path_usage(
                "legacy_compat_mapping_usage",
                "response_segments._normalize_aliases",
                detail="persist->content",
            )
            normalized["content"] = bool(normalized.get("persist"))

        # Deprecated alias migration (read-compat only)
        if normalized.get("tool") is None and normalized.get("tool_calls") is not None:
            record_path_usage(
                "legacy_compat_mapping_usage",
                "response_segments._normalize_aliases",
                detail="tool_calls->tool",
            )
            normalized["tool"] = bool(normalized.get("tool_calls"))

        return normalized

    @staticmethod
    def resolve(config: dict[str, Any] | None) -> dict[str, Any]:
        """Extract response_segments from the latest or deprecated config structure."""
        if not isinstance(config, dict):
            return {}

        response_segments = config.get("response_segments")
        if isinstance(response_segments, dict):
            return ResponseSegmentsResolver._normalize_aliases(response_segments)

        visibility = config.get("context_visibility") or {}
        response_segments = visibility.get("response_segments")
        return ResponseSegmentsResolver._normalize_aliases(response_segments)

    @staticmethod
    def should_persist_to_db(
        response_segments: dict[str, Any],
        config: dict[str, Any] | None,
    ) -> bool:
        """Decide whether the processor output should be persisted.

        Priority:
        1. response_segments.content (canonical)
        2. response_segments.persist (deprecated alias)
        3. capture_content_segments (deprecated config key)
        4. default=True
        """
        if isinstance(response_segments, dict) and "content" in response_segments:
            value = response_segments.get("content")
            if value is not None:
                return bool(value)

        # Deprecated alias fallback for direct caller compatibility
        if isinstance(response_segments, dict) and "persist" in response_segments:
            value = response_segments.get("persist")
            if value is not None:
                record_path_usage(
                    "legacy_compat_mapping_usage",
                    "response_segments.should_persist_to_db",
                    detail="persist_alias_fallback",
                )
                return bool(value)

        capture_flag = None
        if isinstance(config, dict):
            capture_flag = config.get("capture_content_segments")
            if capture_flag is None:
                visibility = config.get("context_visibility") or {}
                capture_flag = visibility.get("capture_content_segments")

        if capture_flag is not None:
            return bool(capture_flag)

        return True

    @staticmethod
    def get_capture_config(
        response_segments: dict[str, Any],
        config: dict[str, Any] | None,
        processor_type: str | ProcessorType,
    ) -> dict[str, bool]:
        """Resolve capture toggles for different processor types.

        DSL 준비: manifest.json의 capture_defaults를 기본값으로 사용.
        response_segments/config에서 오버라이드 가능.

        우선순위:
        1. response_segments (명시적 설정)
        2. config/context_visibility (구식 설정)
        3. manifest capture_defaults (타입별 기본값)
        4. True (최종 폴백)
        """
        # Normalize to string for comparison
        ptype = processor_type.value if isinstance(processor_type, ProcessorType) else processor_type

        # manifest에서 capture_defaults 가져오기
        manifest_defaults = _get_manifest_capture_defaults(ptype)

        def _resolve_flag(key: str) -> bool:
            # 1. response_segments에서 명시적 설정 확인
            lookup_keys = [key]
            if key == "tool_calls":
                lookup_keys.append("tool")  # Graph-only nodes sometimes use "tool"
            elif key == "tool":
                lookup_keys.append("tool_calls")  # Legacy alias fallback
            elif key == SegmentType.CONTENT.value:
                lookup_keys.append("persist")  # Deprecated alias

            for lookup_key in lookup_keys:
                if lookup_key in response_segments and response_segments[lookup_key] is not None:
                    return bool(response_segments[lookup_key])

            # 2. config/context_visibility에서 구식 설정 확인
            deprecated_keys = [f"capture_{key}_segments"]
            if key == "tool_calls":
                deprecated_keys.append("capture_tool_segments")

            if isinstance(config, dict):
                visibility = config.get("context_visibility") or {}
                visibility = visibility if isinstance(visibility, dict) else {}

                for source in (config, visibility):
                    for deprecated_key in deprecated_keys:
                        if deprecated_key in source and source[deprecated_key] is not None:
                            return bool(source[deprecated_key])
                    if key == "tool":
                        legacy_key = "capture_tool_calls_segments"
                        if legacy_key in source and source[legacy_key] is not None:
                            return bool(source[legacy_key])

            # 3. manifest capture_defaults 사용
            if key in manifest_defaults:
                return bool(manifest_defaults[key])

            # 4. 최종 폴백: True
            return True

        # manifest의 capture_defaults 키들을 기반으로 결과 빌드
        # manifest에 정의된 키가 없으면 기본 키셋 사용
        result_keys = (
            set(manifest_defaults.keys()) if manifest_defaults else {"thinking", "content", "tool", "tool_output"}
        )

        result = {}
        for key in result_keys:
            # tool_calls → tool 키로 결과 저장 (호환성)
            result_key = "tool" if key == "tool_calls" else key
            result[result_key] = _resolve_flag(key)

        return result


__all__ = ["ResponseSegmentsResolver"]
