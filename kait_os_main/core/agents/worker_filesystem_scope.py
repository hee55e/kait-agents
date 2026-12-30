"""Filesystem scope of a worktree-isolated subagent worker (single rule, two consumers).

``isolation: worktree`` means the worker works inside its own checkout. That
has to hold at the FINAL physical target, not at the spelling of an argument:
a logical mount path (``project://other/x``) is a URI until the mount owner
resolves it, and a relative path is meaningless until something chooses its
base. So this module owns one rule and both consumers call it:

    tools/.../runtime/pipeline.py   early binding of raw shell/filesystem args
                                    (defaults an omitted shell cwd, refuses an
                                    obvious escape before the gate dispatches)
    core/filesystem/file_service.py the canonical final owner: every handler
                                    path (read/write/copy/move/batch/discovery)
                                    resolves here, after mount resolution

Rules
-----
* empty / ``.`` -> the checkout root (never the first broad allowed root).
* relative      -> resolved against the checkout root.
* absolute or mount-resolved physical path -> must be inside the checkout,
  otherwise refused, with ONE exception: a *read* of a path that lies inside a
  mount which grants ``read`` and grants neither ``write`` nor ``cwd`` nor
  ``execute`` (a read-only Skill artifact reference). Anything that writes,
  runs, or becomes a working directory is confined without exception.

Deliberately dependency-light: the worker payload is read as a plain mapping
and no symbol of ``core.agents.contracts``/``worker_contract`` is imported at
module level, so a mixed-version hot reload can never break the ordinary
(non-worker) filesystem path through this module.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

WORKER_PIPELINE_KEY: Final[str] = "subagent_worker"
WORKTREE_SCOPE_ERROR_CODE: Final[str] = "subagent_worktree_scope_escape"
# Capabilities that may never leave the checkout, whatever a mount grants.
CONFINED_CAPABILITIES: Final[frozenset[str]] = frozenset({"write", "cwd", "execute"})


def worker_worktree_root(context: Mapping[str, Any] | None) -> str | None:
    """The checkout a worktree-isolated worker is confined to, or None.

    Reads the server-owned worker payload only; request metadata is never an
    authority. Returns None for an ordinary turn and for a worker without
    ``isolation: worktree``.
    """
    if not isinstance(context, Mapping):
        return None
    payload = context.get(WORKER_PIPELINE_KEY)
    if payload is None:
        return None
    worktree = payload.get("worktree") if isinstance(payload, Mapping) else getattr(payload, "worktree", None)
    if not isinstance(worktree, Mapping):
        return None
    path = str(worktree.get("path") or "").strip()
    return path or None


def _normalize(path: str | Path) -> Path:
    return Path(str(path)).expanduser().resolve()


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _readable_reference_mount(resolved: Path, mounts: Any) -> Any | None:
    """A mount that admits READING ``resolved`` and grants no write/cwd/execute."""
    for mount in mounts or []:
        try:
            if not bool(getattr(mount, "read", False)):
                continue
            if any(bool(getattr(mount, name, False)) for name in CONFINED_CAPABILITIES):
                continue
            if _is_within(resolved, _normalize(getattr(mount, "physical_path", "") or "")):
                return mount
        except (OSError, RuntimeError, TypeError, ValueError):
            continue
    return None


def confine_worker_path(
    raw_path: Any,
    *,
    worktree_root: str,
    capability: str = "read",
    mounts: Any = (),
    key: str = "path",
    already_physical: bool = False,
) -> Path:
    """Return the physical path this worker may act on, or raise ``PermissionError``.

    ``already_physical`` marks a path the mount owner has already resolved: it
    is judged as absolute even if it looks relative.
    """
    root = _normalize(worktree_root)
    text = str(raw_path or "").strip()
    if text in ("", ".", "./", ".\\"):
        return root
    candidate = Path(text).expanduser()
    resolved = (candidate if candidate.is_absolute() or already_physical else root / candidate).resolve()
    if _is_within(resolved, root):
        return resolved
    requested = str(capability or "read").strip().lower() or "read"
    if requested not in CONFINED_CAPABILITIES and _readable_reference_mount(resolved, mounts) is not None:
        # Read-only reference (Skill artifact and the like): admitted as a read.
        return resolved
    raise PermissionError(
        f"{WORKTREE_SCOPE_ERROR_CODE}:{key}={text!r} ({requested}) is outside the worker's isolated checkout {root}"
    )


__all__ = [
    "CONFINED_CAPABILITIES",
    "WORKER_PIPELINE_KEY",
    "WORKTREE_SCOPE_ERROR_CODE",
    "confine_worker_path",
    "worker_worktree_root",
]
