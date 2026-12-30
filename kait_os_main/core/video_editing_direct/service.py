from __future__ import annotations

import time
from typing import Any

from .contracts import VIDEO_EDIT_ACTIONS, VideoEditingError
from .operations import VideoEditingOperations


class VideoEditingService:
    """Thin action/result-envelope facade over VideoEditingOperations."""

    def __init__(self) -> None:
        self._ops = VideoEditingOperations()

    def dispatch(self, params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
        normalized = dict(params or {})
        options = normalized.pop("options", None)
        if isinstance(options, dict):
            for key, value in options.items():
                normalized.setdefault(str(key), value)
        adaptive = normalized.pop("_adaptive_kwargs", None)
        if isinstance(adaptive, dict):
            for key, value in adaptive.items():
                normalized.setdefault(str(key), value)
        action = str(normalized.get("action") or "").strip().lower()
        started = time.perf_counter()
        try:
            if not action:
                raise VideoEditingError("action is required", error_code="invalid_action")
            if action not in VIDEO_EDIT_ACTIONS:
                raise VideoEditingError(
                    "unsupported video_edit action",
                    error_code="invalid_action",
                    detail={"action": action, "supported_actions": list(VIDEO_EDIT_ACTIONS)},
                )
            data = getattr(self._ops, f"_{action}")(normalized, context or {})
            return {
                "success": True,
                "ok": True,
                "action": action,
                "data": data,
                "summary": self._summary(action, data),
                "meta": {
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                    "source": "kait_video_editing_direct",
                    "trace_id": (context or {}).get("trace_id"),
                },
            }
        except VideoEditingError as exc:
            return {
                "success": False,
                "ok": False,
                "action": action or None,
                "error": str(exc),
                "error_message": str(exc),
                "error_code": exc.error_code,
                "detail": exc.detail,
                "meta": {
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                    "source": "kait_video_editing_direct",
                    "trace_id": (context or {}).get("trace_id") if context else None,
                },
            }
        except Exception as exc:  # pragma: no cover
            return {
                "success": False,
                "ok": False,
                "action": action or None,
                "error": str(exc),
                "error_message": str(exc),
                "error_code": "unexpected_video_editing_error",
                "detail": {"exception_type": exc.__class__.__name__},
                "meta": {
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                    "source": "kait_video_editing_direct",
                },
            }

    def _summary(self, action: str, data: Any) -> str:
        if action == "inventory" and isinstance(data, dict):
            return f"inventoried {len(data.get('videos') or [])} video(s)"
        if action == "pack" and isinstance(data, dict):
            return f"packed {data.get('transcript_count', 0)} transcript(s), {data.get('phrase_count', 0)} phrase(s)"
        if action == "self_eval" and isinstance(data, dict):
            return "self-eval passed" if data.get("passed") else "self-eval reported issues"
        return f"video_edit action={action} completed"


_SERVICE: VideoEditingService | None = None


def get_video_editing_service() -> VideoEditingService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = VideoEditingService()
    return _SERVICE
