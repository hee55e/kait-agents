"""Native model surface for the screens the owner chose to keep.

Why this is a separate tool instead of a ``browser`` action
----------------------------------------------------------
``browser.json`` is a flat action surface with a 48-value enum and an
``action_contract`` that mirrors it; adding keep/recall there would grow a contract that every
browser caller reads, for a capability that never touches a live session. ``browser_login_input``
already proved the smaller shape works: one narrow tool, its own JSON manual, registered on the
same connector.

What it deliberately does not do
--------------------------------
* **No capture.** Nothing here drives a browser. The caller passes the screenshot it already
  took, as a ``/files/`` reference or a data URL, so keeping a screen costs no second capture
  and the model never has to echo a base64 payload back as an argument.
* **No timer.** A screen is kept only when asked for. Continuous capture is a different
  product with different privacy and disk consequences.
* **No shared bucket.** An unidentified caller is refused rather than written to a common
  owner directory, because recall from someone else's screens is worse than no recall.
"""

from __future__ import annotations

from typing import Any

from kait_os_main.services.browser.screen_memory import (
    MAX_ENTRIES_PER_OWNER,
    files_url_for_image,
    forget_screen,
    recall_screens,
    remember_screen,
)

_ACTIONS = ("remember", "recall", "forget")


def _owner_from_context() -> str | None:
    """The owner whose screens these are, from the executing request's own context."""

    from kait_os_main.tools.tool_context import get_tool_execution_context

    context = get_tool_execution_context()
    for key in ("user_id", "current_user_id", "owner_id", "owner_profile_id"):
        value = context.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _image_part(url: str) -> dict[str, Any]:
    return {"type": "image_url", "image_url": {"url": url, "detail": "auto"}}


def _recall_parts(entries: list[Any]) -> list[dict[str, Any]]:
    """One text line per kept screen, then the screens themselves as images."""

    lines: list[str] = []
    images: list[dict[str, Any]] = []
    for entry in entries:
        url = files_url_for_image(entry.image_path)
        caption = entry.title or entry.url or "(no title)"
        stamp = entry.captured_at
        line = f"{stamp} | {caption}"
        if entry.note:
            line = f"{line} | {entry.note}"
        lines.append(f"{line} | entry_id={entry.entry_id}")
        if url is not None:
            images.append(_image_part(url))
    header = f"{len(entries)} kept screen(s), newest first." if entries else "No kept screens matched."
    text = "\n".join([header, *lines])
    return [{"type": "text", "text": text}, *images]


async def browser_screen_memory(
    action: str,
    image: str | None = None,
    url: str | None = None,
    title: str | None = None,
    note: str | None = None,
    viewport_id: str | None = None,
    entry_id: str | None = None,
    query: str | None = None,
    limit: int | None = None,
    since: str | None = None,
) -> dict[str, Any]:
    """Keep, recall, or forget the screens the owner chose to remember."""

    normalized_action = str(action or "").strip().lower()
    if normalized_action not in _ACTIONS:
        return {
            "success": False,
            "action": normalized_action or None,
            "error": f"action must be one of {', '.join(_ACTIONS)}",
        }

    owner = _owner_from_context()
    if owner is None:
        # A shared bucket would let one owner recall another's screens.
        return {
            "success": False,
            "action": normalized_action,
            "error_code": "screen_memory_owner_unknown",
            "error": "The executing request carries no owner identity, so a screen cannot be kept or recalled.",
        }

    if normalized_action == "remember":
        if not isinstance(image, str) or not image.strip():
            return {
                "success": False,
                "action": "remember",
                "error_code": "screen_memory_image_required",
                "error": "Pass the screenshot to keep as a /files/ URL, a path under the files root, or a data URL.",
            }
        entry = remember_screen(
            owner=owner,
            image=image,
            url=url,
            title=title,
            note=note,
            viewport_id=viewport_id,
        )
        if entry is None:
            return {
                "success": False,
                "action": "remember",
                "error_code": "screen_memory_image_unusable",
                "error": "That image could not be read as a jpeg/png/webp under 4MB, so nothing was kept.",
            }
        return {
            "success": True,
            "action": "remember",
            "entry": entry.to_dict(include_image_path=False),
            "image_url": files_url_for_image(entry.image_path),
        }

    if normalized_action == "recall":
        entries = recall_screens(
            owner=owner,
            query=query,
            limit=limit if isinstance(limit, int) else 20,
            since=since,
        )
        return {
            "success": True,
            "action": "recall",
            "count": len(entries),
            "limit_max": MAX_ENTRIES_PER_OWNER,
            "entries": [entry.to_dict(include_image_path=False) for entry in entries],
            "content": _recall_parts(entries),
        }

    removed = forget_screen(owner=owner, entry_id=entry_id)
    return {
        "success": removed,
        "action": "forget",
        "entry_id": entry_id,
        "error_code": None if removed else "screen_memory_entry_not_found",
        "error": None if removed else "No kept screen has that entry_id.",
    }


__all__ = ["browser_screen_memory"]
