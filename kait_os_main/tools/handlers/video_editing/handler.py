from __future__ import annotations

from typing import Any

from kait_os_main.core.video_editing_direct import get_video_editing_service


def _normalize(params: dict[str, Any] | None, *, action: str | None = None) -> dict[str, Any]:
    normalized = dict(params or {})
    options = normalized.pop("options", None)
    if isinstance(options, dict):
        for key, value in options.items():
            normalized.setdefault(str(key), value)
    adaptive = normalized.pop("_adaptive_kwargs", None)
    if isinstance(adaptive, dict):
        for key, value in adaptive.items():
            normalized.setdefault(str(key), value)
    if action:
        normalized["action"] = action
    else:
        normalized["action"] = str(normalized.get("action") or "").strip().lower()
    return normalized


def video_edit(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_video_editing_service().dispatch(_normalize(params), context=context)


def video_inventory(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_video_editing_service().dispatch(_normalize(params, action="inventory"), context=context)


def video_transcribe(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_video_editing_service().dispatch(_normalize(params, action="transcribe"), context=context)


def video_transcribe_batch(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_video_editing_service().dispatch(_normalize(params, action="transcribe_batch"), context=context)


def video_pack_transcripts(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_video_editing_service().dispatch(_normalize(params, action="pack"), context=context)


def video_timeline_view(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_video_editing_service().dispatch(_normalize(params, action="timeline_view"), context=context)


def video_plan_overlays(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_video_editing_service().dispatch(_normalize(params, action="plan_overlays"), context=context)


def video_generate_overlays(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_video_editing_service().dispatch(_normalize(params, action="generate_overlays"), context=context)


def video_execute_overlay_workers(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_video_editing_service().dispatch(_normalize(params, action="execute_overlay_workers"), context=context)


def video_submit_overlay_workers(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_video_editing_service().dispatch(_normalize(params, action="submit_overlay_workers"), context=context)


def video_overlay_worker_status(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_video_editing_service().dispatch(_normalize(params, action="overlay_worker_status"), context=context)


def video_render_edl(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_video_editing_service().dispatch(_normalize(params, action="render"), context=context)


def video_self_eval(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    return get_video_editing_service().dispatch(_normalize(params, action="self_eval"), context=context)
