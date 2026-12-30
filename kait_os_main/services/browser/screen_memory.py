"""Screen memory: screens the owner chose to keep, so "what was I doing earlier" has an answer.

Why this exists
---------------
Nothing in KAIT remembered what was on screen. The browser live view shows the *current* frame
and drops the previous one on purpose (a stale login form is worse than none), so once a page
was navigated away there was no way back to it. Asking "what did I do earlier" could only be
answered by guessing from chat history, which does not know what the screen showed.

This module is the store for that. It is deliberately **manual**: nothing is captured on a
timer. A screen is kept only when someone decides it is worth keeping, because continuous
capture is a different product with different privacy and disk consequences, and Aside's own
version of it is a source of complaints rather than a feature.

Design rules
------------
* **A kept screen is a durable record.** The image is written under KAIT's own files root and
  the entry is appended to an index, so it survives a restart. An in-memory ring would lose
  exactly the screens the owner meant to keep.
* **Recall is newest-first and bounded.** "What did I do earlier" is a question about recent
  time, and an unbounded read would grow without limit.
* **The store is bounded.** A per-owner cap prunes the oldest entries, so a habit of keeping
  screens cannot fill the disk. The cap is generous; manual use is low volume.
* **A malformed index line is skipped, not fatal.** One bad write must not make every earlier
  memory unreadable.
* **Nothing here reads the screen.** It stores what it is handed. Capturing is the caller's
  job (the live view already produces frames).
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Manual use is low volume; this only exists so a habit cannot grow without limit.
MAX_ENTRIES_PER_OWNER = 500
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_NOTE_CHARS = 2000
MAX_TEXT_CHARS = 2048

_ALLOWED_IMAGE_PREFIXES = (
    ("data:image/jpeg;base64,", ".jpg"),
    ("data:image/png;base64,", ".png"),
    ("data:image/webp;base64,", ".webp"),
)

# The public URL prefix that makes a file under the files root visible again.
_FILES_URL_PREFIX = "/files/"

# Extensions a kept screen may have. A reference outside this set is not an image.
_EXTENSION_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

# An owner id becomes a directory name. Keep it to characters that cannot escape the root.
_SAFE_OWNER = re.compile(r"[^A-Za-z0-9._-]+")


def _normalize_text(value: object, *, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text[:limit] if text else None


def _owner_key(owner: object) -> str:
    raw = _normalize_text(owner, limit=128) or "owner"
    safe = _SAFE_OWNER.sub("-", raw).strip("-._")
    return safe or "owner"


def screen_memory_root() -> Path:
    """KAIT's own root for kept screens. Never created here.

    Follows the browser-artifacts convention (``browser/downloads``, ``browser/profiles``), so
    browser-owned data stays under one folder.
    """

    from kait_os_main.core.config import Config

    return Path(Config.FILES_DIR).resolve() / "browser" / "screen-memory"


def _owner_dir(owner: object) -> Path:
    return screen_memory_root() / _owner_key(owner)


def _index_path(owner: object) -> Path:
    return _owner_dir(owner) / "index.jsonl"


@dataclass(frozen=True, slots=True)
class ScreenMemoryEntry:
    """One kept screen."""

    entry_id: str
    owner: str
    captured_at: str
    image_path: str
    url: str | None = None
    title: str | None = None
    note: str | None = None
    viewport_id: str | None = None
    width: int | None = None
    height: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, *, include_image_path: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "entry_id": self.entry_id,
            "captured_at": self.captured_at,
            "url": self.url,
            "title": self.title,
            "note": self.note,
            "viewport_id": self.viewport_id,
            "width": self.width,
            "height": self.height,
        }
        if include_image_path:
            payload["image_path"] = self.image_path
        if self.metadata:
            payload["metadata"] = dict(self.metadata)
        return {key: value for key, value in payload.items() if value is not None}


def _decode_image(image: object) -> tuple[bytes, str] | None:
    """Decode a data-URL image into bytes and the extension its MIME type implies."""

    if not isinstance(image, str):
        return None
    text = image.strip()
    for prefix, extension in _ALLOWED_IMAGE_PREFIXES:
        if not text.startswith(prefix):
            continue
        payload = text[len(prefix):]
        if not payload:
            return None
        try:
            raw = base64.b64decode(payload, validate=False)
        except (binascii.Error, ValueError):
            return None
        if not raw or len(raw) > MAX_IMAGE_BYTES:
            return None
        return raw, extension
    return None


def _files_root() -> Path:
    """KAIT's files root, read fresh so a test can redirect it."""

    from kait_os_main.core.config import Config

    return Path(Config.FILES_DIR).resolve()


def _resolve_files_reference(reference: str) -> Path | None:
    """Map a ``/files/`` URL or an absolute path to a real file under the files root.

    Anything that resolves outside the root is refused: a stored screen must never be
    an arbitrary file the caller pointed at.
    """

    text = reference.strip()
    candidate = (
        _files_root() / text[len(_FILES_URL_PREFIX):]
        if text.startswith(_FILES_URL_PREFIX)
        else Path(text)
    )
    try:
        resolved = candidate.resolve()
        resolved.relative_to(_files_root())
    except (ValueError, OSError):
        return None
    return resolved


def load_image_source(image: object) -> tuple[bytes, str] | None:
    """Bytes and extension for a data URL, a ``/files/`` URL, or a path under the files root.

    The reference form exists so the model can keep the screenshot it just took without
    echoing the whole base64 payload back as a tool argument.
    """

    if not isinstance(image, str):
        return None
    text = image.strip()
    if not text:
        return None
    if text.startswith("data:"):
        return _decode_image(text)
    path = _resolve_files_reference(text)
    if path is None or not path.is_file():
        return None
    extension = path.suffix.lower()
    if extension not in _EXTENSION_MIME:
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        return None
    return raw, (".jpg" if extension == ".jpeg" else extension)


def files_url_for_image(image_path: object) -> str | None:
    """The ``/files/`` URL that makes a kept image visible again."""

    if not isinstance(image_path, str) or not image_path.strip():
        return None
    try:
        relative = Path(image_path).resolve().relative_to(_files_root())
    except (ValueError, OSError):
        return None
    return f"{_FILES_URL_PREFIX}{relative.as_posix()}"


def _read_index(owner: object) -> list[dict[str, Any]]:
    """Every readable entry, oldest first. A malformed line is skipped."""

    path = _index_path(owner)
    try:
        text = path.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return []
    entries: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get("entry_id"), str):
            entries.append(parsed)
    return entries


def _write_index(owner: object, entries: list[dict[str, Any]]) -> None:
    path = _index_path(owner)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries)
    path.write_text(f"{body}\n" if body else "", encoding="utf-8")


def _prune(owner: object, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the newest ``MAX_ENTRIES_PER_OWNER`` entries and delete the images of the rest."""

    if len(entries) <= MAX_ENTRIES_PER_OWNER:
        return entries
    keep = entries[-MAX_ENTRIES_PER_OWNER:]
    for stale in entries[: len(entries) - MAX_ENTRIES_PER_OWNER]:
        image_path = stale.get("image_path")
        if isinstance(image_path, str):
            try:
                Path(image_path).unlink(missing_ok=True)
            except OSError:
                pass
    return keep


def remember_screen(
    *,
    owner: object,
    image: object,
    url: object = None,
    title: object = None,
    note: object = None,
    viewport_id: object = None,
    width: object = None,
    height: object = None,
    metadata: dict[str, Any] | None = None,
    captured_at: str | None = None,
) -> ScreenMemoryEntry | None:
    """Keep one screen. Returns the stored entry, or None when the image is unusable.

    Refusing an unusable image is deliberate: an entry with no picture would answer "what did
    I do earlier" with a URL and nothing to look at, which is worse than not keeping it.
    """

    decoded = load_image_source(image)
    if decoded is None:
        return None
    raw, extension = decoded

    entry_id = uuid.uuid4().hex
    owner_dir = _owner_dir(owner)
    image_path = owner_dir / f"{entry_id}{extension}"
    try:
        owner_dir.mkdir(parents=True, exist_ok=True)
        image_path.write_bytes(raw)
    except OSError:
        return None

    entry = ScreenMemoryEntry(
        entry_id=entry_id,
        owner=_owner_key(owner),
        captured_at=captured_at or datetime.now(UTC).isoformat(),
        image_path=str(image_path),
        url=_normalize_text(url, limit=MAX_TEXT_CHARS),
        title=_normalize_text(title, limit=MAX_TEXT_CHARS),
        note=_normalize_text(note, limit=MAX_NOTE_CHARS),
        viewport_id=_normalize_text(viewport_id, limit=MAX_TEXT_CHARS),
        width=width if isinstance(width, int) and width > 0 else None,
        height=height if isinstance(height, int) and height > 0 else None,
        metadata=dict(metadata or {}),
    )

    entries = _read_index(owner)
    entries.append(entry.to_dict())
    _write_index(owner, _prune(owner, entries))
    return entry


def _matches(entry: dict[str, Any], query: str) -> bool:
    needle = query.casefold()
    for key in ("url", "title", "note"):
        value = entry.get(key)
        if isinstance(value, str) and needle in value.casefold():
            return True
    return False


def recall_screens(
    *,
    owner: object,
    query: object = None,
    limit: int = 20,
    since: str | None = None,
) -> list[ScreenMemoryEntry]:
    """Kept screens, newest first. ``query`` matches url, title, or note.

    ``since`` is an ISO timestamp; entries captured before it are dropped. A caller that cannot
    parse it gets the unfiltered list rather than an error, because recall is a read path.
    """

    entries = _read_index(owner)
    needle = _normalize_text(query, limit=MAX_TEXT_CHARS)
    if needle is not None:
        entries = [entry for entry in entries if _matches(entry, needle)]
    if since:
        entries = [
            entry for entry in entries
            if isinstance(entry.get("captured_at"), str) and entry["captured_at"] >= since
        ]
    entries.sort(key=lambda entry: str(entry.get("captured_at") or ""), reverse=True)
    bounded = max(1, min(int(limit) if isinstance(limit, int) else 20, MAX_ENTRIES_PER_OWNER))

    recalled: list[ScreenMemoryEntry] = []
    for entry in entries[:bounded]:
        recalled.append(
            ScreenMemoryEntry(
                entry_id=str(entry.get("entry_id")),
                owner=_owner_key(owner),
                captured_at=str(entry.get("captured_at") or ""),
                image_path=str(entry.get("image_path") or ""),
                url=entry.get("url") if isinstance(entry.get("url"), str) else None,
                title=entry.get("title") if isinstance(entry.get("title"), str) else None,
                note=entry.get("note") if isinstance(entry.get("note"), str) else None,
                viewport_id=entry.get("viewport_id") if isinstance(entry.get("viewport_id"), str) else None,
                width=entry.get("width") if isinstance(entry.get("width"), int) else None,
                height=entry.get("height") if isinstance(entry.get("height"), int) else None,
                metadata=entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {},
            )
        )
    return recalled


def forget_screen(*, owner: object, entry_id: object) -> bool:
    """Delete one kept screen and its image. Returns whether anything was removed."""

    normalized = _normalize_text(entry_id, limit=128)
    if normalized is None:
        return False
    entries = _read_index(owner)
    remaining: list[dict[str, Any]] = []
    removed = False
    for entry in entries:
        if str(entry.get("entry_id")) == normalized:
            image_path = entry.get("image_path")
            if isinstance(image_path, str):
                try:
                    Path(image_path).unlink(missing_ok=True)
                except OSError:
                    pass
            removed = True
            continue
        remaining.append(entry)
    if removed:
        _write_index(owner, remaining)
    return removed


__all__ = [
    "MAX_ENTRIES_PER_OWNER",
    "ScreenMemoryEntry",
    "files_url_for_image",
    "forget_screen",
    "load_image_source",
    "recall_screens",
    "remember_screen",
    "screen_memory_root",
]
