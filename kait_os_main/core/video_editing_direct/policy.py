"""Resource-scoped filesystem admission for direct video editing calls."""
from __future__ import annotations

from typing import Any, Iterable

from kait_os_main.core.filesystem import FileService

_LOCAL_PATH_FIELDS = frozenset({
    "project_dir", "source_dir", "source", "output", "transcript", "phrase_index",
    "edl_path", "rendered_video", "edit_dir", "videos_dir", "generated_overlay_slots_path",
    "video", "video_path", "out",
})
_LOCAL_PATH_LIST_FIELDS = frozenset({"sources", "source_paths", "transcripts", "slot_manifest_paths", "manifests"})
_WRITE_ACTIONS = frozenset({
    "create_project", "inventory", "transcribe", "transcribe_batch", "pack", "draft_edl",
    "timeline_view",
    "plan_overlays", "generate_overlays", "execute_overlay_workers", "submit_overlay_workers",
    "render", "self_eval", "full_pipeline",
})


def _containers(args: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    options = args.get("options")
    adaptive = args.get("_adaptive_kwargs")
    return (args, options if isinstance(options, dict) else {}, adaptive if isinstance(adaptive, dict) else {})


def iter_local_paths(args: dict[str, Any]) -> Iterable[str]:
    for container in _containers(args):
        for field in _LOCAL_PATH_FIELDS:
            value = container.get(field)
            if isinstance(value, str) and value.strip():
                yield value.strip()
        for field in _LOCAL_PATH_LIST_FIELDS:
            values = container.get(field) or ()
            if isinstance(values, str):
                values = (values,)
            if not isinstance(values, (list, tuple)):
                continue
            for value in values:
                if isinstance(value, dict) and field in {"sources", "source_paths"}:
                    value = value.get("path") or value.get("value") or value.get("source")
                if isinstance(value, str) and value.strip():
                    yield value.strip()


def call_uses_local_filesystem(args: dict[str, Any]) -> bool:
    return next(iter(iter_local_paths(args)), None) is not None


def access_mode(args: dict[str, Any]) -> str:
    return "write" if str(args.get("action") or "").strip().lower() in _WRITE_ACTIONS else "read"


async def admit_local_filesystem_resources(
    args: dict[str, Any],
    context: dict[str, Any],
) -> None:
    file_service = FileService.from_context(context)
    operation = access_mode(args)
    for raw_path in iter_local_paths(args):
        await file_service.admit_path(
            raw_path,
            default_to_allowed=False,
            operation=operation,
        )
