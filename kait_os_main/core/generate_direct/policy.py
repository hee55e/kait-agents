"""Resource-scoped filesystem policy for generate run sources and outputs."""
from __future__ import annotations

from typing import Any, Iterable

from kait_os_main.core.filesystem import FileService

_LOCAL_KINDS = frozenset({"local_path", "workspace_path"})


def _source_claims(sources: Any) -> Iterable[tuple[str, bool]]:
    for source in sources or ():
        if not isinstance(source, dict):
            continue
        kind = str(source.get("kind") or "").strip().lower()
        value = source.get("value")
        if kind in _LOCAL_KINDS and isinstance(value, str) and value.strip():
            yield value.strip(), kind == "workspace_path"


def iter_local_filesystem_claims(args: dict[str, Any]) -> Iterable[tuple[str, str, bool]]:
    if str(args.get("action") or "").strip().lower() != "run":
        return
    for value, default_to_allowed in _source_claims(args.get("sources")):
        yield value, "read", default_to_allowed
    for item in args.get("items") or ():
        if not isinstance(item, dict):
            continue
        for value, default_to_allowed in _source_claims(item.get("sources")):
            yield value, "read", default_to_allowed
    options = args.get("options")
    output = options.get("output") if isinstance(options, dict) else None
    option_destination = output.get("destination") if isinstance(output, dict) else None
    if isinstance(option_destination, str) and option_destination.strip():
        yield option_destination.strip(), "write", True
    for item in args.get("items") or ():
        if not isinstance(item, dict):
            continue
        item_options = item.get("options")
        item_output = item_options.get("output") if isinstance(item_options, dict) else None
        item_destination = item_output.get("destination") if isinstance(item_output, dict) else None
        if isinstance(item_destination, str) and item_destination.strip():
            yield item_destination.strip(), "write", True


def call_uses_local_filesystem(args: dict[str, Any]) -> bool:
    return next(iter(iter_local_filesystem_claims(args)), None) is not None


async def admit_local_filesystem_resources(
    args: dict[str, Any],
    context: dict[str, Any],
) -> None:
    file_service = FileService.from_context(context)
    for raw_path, operation, default_to_allowed in iter_local_filesystem_claims(args):
        await file_service.admit_path(
            raw_path,
            default_to_allowed=default_to_allowed,
            operation=operation,
        )
