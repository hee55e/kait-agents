"""Resource-scoped filesystem policy for delegation attachments."""
from __future__ import annotations

from typing import Any, Iterable

from kait_os_main.core.filesystem import FileService

_ACTIONS = frozenset({"delegate", "delegate_batch", "continue_ticket"})

_NONLOCAL_ATTACHMENT_PREFIXES = (
    "/files/",
    "http://",
    "https://",
    "data:",
    "runtime-asset://",
    "assets://",
)


def iter_local_attachment_paths(args: dict[str, Any]) -> Iterable[str]:
    if str(args.get("action") or "").strip().lower() not in _ACTIONS:
        return
    attachment_groups = [args.get("attachments") or ()]
    if str(args.get("action") or "").strip().lower() == "delegate_batch":
        attachment_groups.extend(
            item.get("attachments") or ()
            for item in args.get("items") or ()
            if isinstance(item, dict)
        )
    for attachments in attachment_groups:
        for value in attachments:
            if not isinstance(value, str):
                continue
            normalized = value.strip()
            if normalized and not normalized.lower().startswith(_NONLOCAL_ATTACHMENT_PREFIXES):
                yield normalized


def call_uses_local_filesystem(args: dict[str, Any]) -> bool:
    return next(iter(iter_local_attachment_paths(args)), None) is not None


async def admit_local_filesystem_resources(
    args: dict[str, Any],
    context: dict[str, Any],
) -> None:
    file_service = FileService.from_context(context)
    for raw_path in iter_local_attachment_paths(args):
        await file_service.admit_path(
            raw_path,
            default_to_allowed=False,
            operation="read",
        )
