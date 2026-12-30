"""Git worktree isolation for subagent workers (Claude Code ``isolation: worktree``).

Owners reused, never duplicated:

    core.permissions.workspace_authority   the caller's trusted project root
                                           (server-written ``project_root`` +
                                           ``workspace_authority.enabled``)
    core.runtime.ports.filesystem          the Owner's filesystem ACL, including
                                           ``read_only`` (a worktree is a write)
    services.git.git_cli.GitCliRunner      argument-list git with allowed-root
                                           guards (no shell, no prompts)
    core.runtime.mounts.build_project_mount the project mount the worker's
                                           shell/file tools resolve against

Lifecycle
---------
provision   ``git worktree add -b kait/worker/<worker_id> <repo>/.kait-runtime/worktrees/<worker_id> <HEAD sha>``
            under the caller's trusted repo root; the checkout is recorded in
            the worker contract (repo_root, path, branch, base_ref) and an
            owner marker is written in the worktree's private git dir.
verify      before every resumed turn: the path exists, git lists it as a
            worktree of the repo on the recorded branch, the marker matches
            the worker; a worktree removed as unchanged by a previous terminal
            is re-provisioned from the recorded base ref, but only if the
            branch ref is absent or still exactly at that base (a ref someone
            else created under the same name is never touched); anything
            else refuses the turn.
settle      at every terminal turn: a worktree that is owned, listed, has no
            commits beyond base_ref and no modified/untracked/ignored files is
            removed (no --force) and its branch ref is deleted atomically only
            if it still points at base_ref; otherwise it is preserved and its
            path and change counts are returned in the terminal receipt.

Nothing here reads a path from request metadata or tool arguments, and no
global/user/repo git configuration is written (long-path support is passed
per invocation with ``-c``).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final
from uuid import UUID

from kait_os_main.core.agents.worker_contract import (
    WORKTREE_STATE_PRESERVED,
    WORKTREE_STATE_PROVISIONED,
    WORKTREE_STATE_REMOVED,
)
from kait_os_main.core.permissions.workspace_authority import WORKSPACE_AUTHORITY_METADATA_KEY

logger = logging.getLogger(__name__)

WORKTREE_DIR_RELATIVE: Final[str] = ".kait-runtime/worktrees"
WORKTREE_BRANCH_PREFIX: Final[str] = "kait/worker/"
WORKTREE_OWNER_MARKER: Final[str] = "kait-worker-owner.json"
WORKTREE_GIT_TIMEOUT_SECONDS: Final[float] = 60.0
# git refuses a worktree whose `.git` gitfile ("gitdir: <repo>/.git/worktrees/<name>\n")
# exceeds PATH_MAX (260 on Windows) in BYTES ("fatal: '$GIT_DIR' too big"); the
# bound below is that exact byte budget so the refusal is explicit and precedes
# any git invocation.
WORKTREE_MAX_GITDIR_BYTES: Final[int] = 259
# Per-invocation git configuration: never persisted anywhere.
_GIT_INVOCATION_CONFIG: Final[tuple[str, ...]] = ("-c", "core.longpaths=true", "-c", "core.quotePath=false")


class WorktreeError(RuntimeError):
    def __init__(self, message: str, *, error_code: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.details = details


def _normalize(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def _within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def trusted_project_root(request_metadata: Mapping[str, Any] | None) -> str | None:
    """The server-written workspace root of the calling turn, or None."""
    if not isinstance(request_metadata, Mapping):
        return None
    authority = request_metadata.get(WORKSPACE_AUTHORITY_METADATA_KEY)
    if not isinstance(authority, Mapping) or authority.get("enabled") is not True:
        return None
    root = request_metadata.get("project_root")
    if not isinstance(root, str) or not root.strip():
        return None
    return root


async def _git_runner(db: Any, *, user_id: UUID, require_write: bool):
    """A runner bound to the Owner's filesystem policy; writes need a non-read-only policy."""
    from kait_os_main.core.runtime.ports.filesystem import load_verified_filesystem_config
    from kait_os_main.services.git.git_cli import GitCliRunner
    from kait_os_main.services.git.models import GitViewportLimits

    config = await load_verified_filesystem_config(db=db, user_id=user_id)
    if require_write and bool(getattr(config, "read_only", False)):
        raise WorktreeError(
            "The Owner's filesystem policy is read-only; a git worktree is a write into the workspace",
            error_code="subagent_worktree_filesystem_read_only",
        )
    limits = GitViewportLimits(git_command_timeout_seconds=WORKTREE_GIT_TIMEOUT_SECONDS)
    return GitCliRunner(
        allowed_roots=list(getattr(config, "allowed_paths", None) or []),
        unrestricted=bool(getattr(config, "unrestricted", False)),
        limits=limits,
    )


def _classify_git_failure(exc: Any) -> tuple[str, str]:
    details = getattr(exc, "details", None) or {}
    stderr = str(details.get("stderr") or "").lower() if isinstance(details, dict) else ""
    if "too long" in stderr or "too big" in stderr or "filename too long" in stderr:
        return "subagent_worktree_path_too_long", "the worktree path is too long for this git/OS configuration"
    if "already exists" in stderr or "already registered" in stderr or "already checked out" in stderr:
        return "subagent_worktree_destination_conflict", "git refuses the worktree destination or branch (already in use)"
    if "not a git repository" in stderr:
        return "subagent_worktree_not_a_repository", "the trusted workspace root is not a git repository"
    return f"subagent_worktree_git_{getattr(exc, 'error_code', 'error')}", str(exc)


def _run(runner: Any, repo: Path, args: list[str], *, check: bool = True):
    from kait_os_main.services.git.models import GitServiceError

    try:
        return runner.run(repo, [*_GIT_INVOCATION_CONFIG, *args], check=check)
    except GitServiceError as exc:
        code, message = _classify_git_failure(exc)
        raise WorktreeError(
            f"git {' '.join(args[:2])} failed: {message}",
            error_code=code,
            details=dict(getattr(exc, "details", None) or {}),
        ) from exc


def _assert_repo_allowed(runner: Any, repo_root: Path) -> Path:
    """Allowed-root guard of the git runner, surfaced as a worktree refusal."""
    from kait_os_main.services.git.models import GitServiceError

    try:
        return runner.assert_repo_allowed(repo_root)
    except GitServiceError as exc:
        raise WorktreeError(
            f"workspace root refused by the Owner's filesystem policy: {exc}",
            error_code=f"subagent_worktree_git_{getattr(exc, 'error_code', 'repo_refused')}",
            details=dict(getattr(exc, "details", None) or {}),
        ) from exc


def _repo_toplevel(runner: Any, repo_root: Path) -> Path:
    result = _run(runner, repo_root, ["rev-parse", "--show-toplevel"])
    top = _normalize(result.stdout.strip())
    if top != repo_root:
        raise WorktreeError(
            "The trusted workspace root is not the top level of a git repository",
            error_code="subagent_worktree_repo_root_mismatch",
            details={"repo_root": str(repo_root), "toplevel": str(top)},
        )
    return top


def worktree_layout(repo_root: str | Path, worker_id: str | UUID) -> tuple[Path, str]:
    """Derived checkout path and branch.

    The branch carries the full worker id (no prefix collisions, atomic ref
    checks). The directory name is the 32-hex worker id (no dashes) because
    git stores the checkout's admin dir under ``.git/worktrees/<dirname>`` and
    the gitfile pointing at it is byte-bounded (see WORKTREE_MAX_GITDIR_BYTES);
    a name collision is impossible for distinct worker ids.
    """
    root = _normalize(repo_root)
    worker_uuid = UUID(str(worker_id))
    return root / WORKTREE_DIR_RELATIVE / worker_uuid.hex, f"{WORKTREE_BRANCH_PREFIX}{worker_uuid}"


def gitdir_pointer_bytes(repo_root: str | Path, path: Path) -> int:
    """Byte size of the gitfile git writes into the checkout (its hard limit is PATH_MAX)."""
    admin = _normalize(repo_root) / ".git" / "worktrees" / path.name
    return len(f"gitdir: {admin.as_posix()}\n".encode("utf-8"))


def _worktree_git_dir(runner: Any, path: Path) -> Path:
    result = _run(runner, path, ["rev-parse", "--git-dir"])
    git_dir = Path(result.stdout.strip())
    if not git_dir.is_absolute():
        git_dir = path / git_dir
    return _normalize(git_dir)


def _write_owner_marker(runner: Any, path: Path, *, worker_id: str, branch: str, base_ref: str) -> None:
    marker = _worktree_git_dir(runner, path) / WORKTREE_OWNER_MARKER
    marker.write_text(
        json.dumps({"worker_id": worker_id, "branch": branch, "base_ref": base_ref, "owner": "kait.subagent_worker"}),
        encoding="utf-8",
    )


def _read_owner_marker(runner: Any, path: Path) -> dict[str, Any] | None:
    try:
        marker = _worktree_git_dir(runner, path) / WORKTREE_OWNER_MARKER
        if not marker.is_file():
            return None
        data = json.loads(marker.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, WorktreeError):
        return None


def _listed_worktrees(runner: Any, repo_root: Path) -> dict[Path, str]:
    """{worktree path: branch ref} from ``git worktree list --porcelain``."""
    result = _run(runner, repo_root, ["worktree", "list", "--porcelain"])
    listed: dict[Path, str] = {}
    current: Path | None = None
    for line in result.stdout.splitlines():
        if line.startswith("worktree "):
            current = _normalize(line[len("worktree "):].strip())
            listed[current] = ""
        elif line.startswith("branch ") and current is not None:
            listed[current] = line[len("branch "):].strip()
    return listed


def _branch_sha(runner: Any, repo_root: Path, branch: str) -> str | None:
    result = _run(runner, repo_root, ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], check=False)
    sha = result.stdout.strip()
    return sha if result.returncode == 0 and sha else None


def _status_counts(runner: Any, path: Path) -> dict[str, int]:
    result = _run(runner, path, ["status", "--porcelain=v1", "--ignored=matching", "--untracked-files=all"])
    counts = {"modified": 0, "untracked": 0, "ignored": 0}
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        code = line[:2]
        if code == "??":
            counts["untracked"] += 1
        elif code == "!!":
            counts["ignored"] += 1
        else:
            counts["modified"] += 1
    return counts


def _head(runner: Any, path: Path) -> str:
    return _run(runner, path, ["rev-parse", "HEAD"]).stdout.strip()


def _check_destination(path: Path, repo_root: Path) -> None:
    if not _within(path, repo_root):
        raise WorktreeError("worktree destination escapes the repository", error_code="subagent_worktree_path_invalid")
    pointer_bytes = gitdir_pointer_bytes(repo_root, path)
    if pointer_bytes > WORKTREE_MAX_GITDIR_BYTES:
        raise WorktreeError(
            f"worktree gitdir pointer would be {pointer_bytes} bytes; git's limit is {WORKTREE_MAX_GITDIR_BYTES} "
            "(repository path too long/deep for a worktree on this platform)",
            error_code="subagent_worktree_path_too_long",
            details={"path": str(path), "gitdir_pointer_bytes": pointer_bytes, "limit": WORKTREE_MAX_GITDIR_BYTES},
        )


def _add_worktree(runner: Any, repo_root: Path, *, path: Path, branch: str, base_ref: str) -> None:
    """Create the checkout: new branch at base_ref, or reuse an existing branch only if it IS at base_ref."""
    existing = _branch_sha(runner, repo_root, branch)
    if existing is None:
        _run(runner, repo_root, ["worktree", "add", "-b", branch, str(path), base_ref])
        return
    if existing != base_ref:
        raise WorktreeError(
            f"branch {branch} already exists and does not point at the worker's base ref; it is not touched",
            error_code="subagent_worktree_branch_conflict",
            details={"branch": branch, "branch_sha": existing, "base_ref": base_ref},
        )
    _run(runner, repo_root, ["worktree", "add", str(path), branch])


async def provision_worker_worktree(
    db: Any,
    *,
    user_id: UUID,
    worker_id: UUID | str,
    request_metadata: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Create the worker's worktree under the caller's trusted workspace root."""
    repo_root_text = trusted_project_root(request_metadata)
    if repo_root_text is None:
        raise WorktreeError(
            "isolation: worktree requires a trusted workspace root on the calling turn "
            "(workspace_authority enabled with a project_root)",
            error_code="subagent_worktree_workspace_unavailable",
        )
    repo_root = _normalize(repo_root_text)
    runner = await _git_runner(db, user_id=user_id, require_write=True)
    _assert_repo_allowed(runner, repo_root)
    _repo_toplevel(runner, repo_root)
    path, branch = worktree_layout(repo_root, worker_id)
    _check_destination(path, repo_root)
    if path.exists():
        raise WorktreeError(
            "worktree destination already exists",
            error_code="subagent_worktree_destination_exists",
            details={"path": str(path)},
        )
    if _branch_sha(runner, repo_root, branch) is not None:
        raise WorktreeError(
            f"branch {branch} already exists; a fresh worker never reuses a foreign ref",
            error_code="subagent_worktree_branch_conflict",
            details={"branch": branch},
        )
    base_ref = _head(runner, repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    _add_worktree(runner, repo_root, path=path, branch=branch, base_ref=base_ref)
    _write_owner_marker(runner, path, worker_id=str(worker_id), branch=branch, base_ref=base_ref)
    return {
        "repo_root": str(repo_root),
        "path": str(_normalize(path)),
        "branch": branch,
        "base_ref": base_ref,
        "state": WORKTREE_STATE_PROVISIONED,
        "created_at": datetime.now(UTC).isoformat(),
    }


async def verify_worker_worktree(
    db: Any,
    *,
    user_id: UUID,
    worker_id: UUID | str,
    worktree: Mapping[str, Any],
) -> dict[str, Any]:
    """Return the worktree record a resumed turn may bind to (re-provisioning a removed one)."""
    repo_root = _normalize(str(worktree.get("repo_root") or ""))
    path = _normalize(str(worktree.get("path") or ""))
    branch = str(worktree.get("branch") or "")
    base_ref = str(worktree.get("base_ref") or "")
    expected_path, expected_branch = worktree_layout(repo_root, worktree.get("owner_worker_id") or worker_id)
    if path != expected_path or branch != expected_branch:
        raise WorktreeError(
            "worktree record does not match the worker's derived layout",
            error_code="subagent_worktree_record_mismatch",
            details={"path": str(path), "branch": branch},
        )
    removed = str(worktree.get("state") or "") == WORKTREE_STATE_REMOVED
    inherited = str(worktree.get("owner_worker_id") or "") not in ("", str(worker_id))
    if inherited and removed:
        raise WorktreeError(
            "inherited worktree was removed by its owning worker; a nested worker cannot re-provision it",
            error_code="subagent_worktree_inherited_missing",
            details={"path": str(path), "owner_worker_id": worktree.get("owner_worker_id")},
        )
    runner = await _git_runner(db, user_id=user_id, require_write=removed)
    _assert_repo_allowed(runner, repo_root)
    _repo_toplevel(runner, repo_root)
    listed = _listed_worktrees(runner, repo_root)
    owner_id = str(worktree.get("owner_worker_id") or worker_id)
    if path.is_dir() and path in listed:
        if listed[path] != f"refs/heads/{branch}":
            raise WorktreeError(
                "worktree is checked out on an unexpected branch",
                error_code="subagent_worktree_branch_mismatch",
                details={"path": str(path), "branch": listed[path]},
            )
        marker = _read_owner_marker(runner, path)
        if not marker or str(marker.get("worker_id")) != owner_id:
            raise WorktreeError(
                "worktree is not owned by this worker",
                error_code="subagent_worktree_not_owned",
                details={"path": str(path)},
            )
        record = dict(worktree)
        if record.get("state") == WORKTREE_STATE_REMOVED:
            record["state"] = WORKTREE_STATE_PROVISIONED
        return record
    if path.exists():
        raise WorktreeError(
            "worktree path exists but git does not list it as a worktree of the repository",
            error_code="subagent_worktree_unregistered_path",
            details={"path": str(path)},
        )
    if path in listed:
        raise WorktreeError(
            "git still registers the worktree path although the directory is gone",
            error_code="subagent_worktree_stale_registration",
            details={"path": str(path)},
        )
    if not removed:
        raise WorktreeError(
            "worktree is missing although it was never removed by the worker lifecycle",
            error_code="subagent_worktree_missing",
            details={"path": str(path), "branch": branch},
        )
    # Removed as unchanged at a previous terminal: re-provision from the same
    # base. An existing branch ref under our name is reused only when it still
    # points at that base; a foreign ref is refused, never deleted.
    _check_destination(path, repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    _add_worktree(runner, repo_root, path=path, branch=branch, base_ref=base_ref)
    _write_owner_marker(runner, path, worker_id=str(worker_id), branch=branch, base_ref=base_ref)
    record = dict(worktree)
    record.update({"state": WORKTREE_STATE_PROVISIONED, "reprovisioned_at": datetime.now(UTC).isoformat()})
    return record


async def settle_worker_worktree(
    db: Any,
    *,
    user_id: UUID,
    worker_id: UUID | str,
    worktree: Mapping[str, Any],
) -> dict[str, Any]:
    """Terminal receipt: remove an owned, unchanged worktree; preserve anything else."""
    repo_root = _normalize(str(worktree.get("repo_root") or ""))
    path = _normalize(str(worktree.get("path") or ""))
    branch = str(worktree.get("branch") or "")
    base_ref = str(worktree.get("base_ref") or "")
    receipt: dict[str, Any] = {"path": str(path), "branch": branch, "base_ref": base_ref}
    if str(worktree.get("owner_worker_id") or "") not in ("", str(worker_id)):
        # A nested worker shares its ancestor's checkout; only the owner settles it.
        receipt.update({"state": worktree.get("state") or WORKTREE_STATE_PROVISIONED, "reason": "inherited_not_owner"})
        return receipt
    if not path.is_dir():
        receipt.update({"state": WORKTREE_STATE_REMOVED, "reason": "already_absent"})
        return receipt
    try:
        runner = await _git_runner(db, user_id=user_id, require_write=True)
        _assert_repo_allowed(runner, repo_root)
        listed = _listed_worktrees(runner, repo_root)
        marker = _read_owner_marker(runner, path)
        owned = (
            listed.get(path) == f"refs/heads/{branch}"
            and bool(marker)
            and str(marker.get("worker_id")) == str(worker_id)
        )
        if not owned:
            receipt.update({"state": WORKTREE_STATE_PRESERVED, "reason": "not_owned"})
            return receipt
        counts = _status_counts(runner, path)
        head = _head(runner, path)
        receipt.update({"changes": counts, "head": head})
        if head != base_ref or any(counts.values()):
            receipt.update({"state": WORKTREE_STATE_PRESERVED, "reason": "changed"})
            return receipt
        # Clean and at base: plain remove (git itself refuses a dirty tree),
        # then delete the ref only if it still equals base_ref (atomic
        # compare-and-delete; a ref moved by someone else stays).
        _run(runner, repo_root, ["worktree", "remove", str(path)])
        ref_delete = _run(
            runner, repo_root, ["update-ref", "-d", f"refs/heads/{branch}", base_ref], check=False
        )
        receipt.update(
            {
                "state": WORKTREE_STATE_REMOVED,
                "reason": "unchanged",
                "branch_deleted": ref_delete.returncode == 0,
            }
        )
        return receipt
    except WorktreeError as exc:
        receipt.update({"state": WORKTREE_STATE_PRESERVED, "reason": exc.error_code, "error": str(exc)})
        return receipt


def worktree_runtime_mount(worktree: Mapping[str, Any]) -> dict[str, Any]:
    from kait_os_main.core.runtime.mounts import build_project_mount

    return build_project_mount(physical_path=str(worktree.get("path") or ""), alias="project://current", write=True).as_metadata()


def bind_worker_worktree_metadata(trusted_metadata: dict[str, Any], contract: Any) -> dict[str, Any]:
    """Point the worker turn's server-written workspace at its worktree.

    Only when the workspace authority already admitted the repository root the
    worktree lives under: the worktree is never an authority source itself.
    """
    worktree = getattr(contract, "worktree", None)
    if not worktree:
        return trusted_metadata
    authority = trusted_metadata.get(WORKSPACE_AUTHORITY_METADATA_KEY)
    admitted_root = trusted_metadata.get("project_root")
    path = _normalize(str(worktree.get("path") or ""))
    if (
        not isinstance(authority, Mapping)
        or authority.get("enabled") is not True
        or not isinstance(admitted_root, str)
        or not _within(path, _normalize(admitted_root))
        or not path.is_dir()
    ):
        trusted_metadata[WORKSPACE_AUTHORITY_METADATA_KEY] = {
            "enabled": False,
            "reason": "subagent_worktree_unbound",
            "worktree": str(path),
        }
        trusted_metadata.pop("project_root", None)
        return trusted_metadata
    trusted_metadata["project_root"] = str(path)
    trusted_metadata[WORKSPACE_AUTHORITY_METADATA_KEY] = {
        "enabled": True,
        "worktree": {"path": str(path), "branch": worktree.get("branch"), "repo_root": worktree.get("repo_root")},
    }
    mounts = [
        mount
        for mount in (trusted_metadata.get("runtime_mounts") or [])
        if isinstance(mount, dict) and mount.get("alias") != "project://current"
    ]
    mounts.append(worktree_runtime_mount(worktree))
    trusted_metadata["runtime_mounts"] = mounts
    return trusted_metadata


def worktree_is_bound(trusted_metadata: Mapping[str, Any] | None, contract: Any) -> bool:
    worktree = getattr(contract, "worktree", None)
    if not worktree:
        return True
    if not isinstance(trusted_metadata, Mapping):
        return False
    authority = trusted_metadata.get(WORKSPACE_AUTHORITY_METADATA_KEY)
    return (
        isinstance(authority, Mapping)
        and authority.get("enabled") is True
        and isinstance(authority.get("worktree"), Mapping)
    )


__all__ = [
    "WORKTREE_BRANCH_PREFIX",
    "WORKTREE_DIR_RELATIVE",
    "WORKTREE_MAX_GITDIR_BYTES",
    "WORKTREE_OWNER_MARKER",
    "WorktreeError",
    "bind_worker_worktree_metadata",
    "gitdir_pointer_bytes",
    "provision_worker_worktree",
    "settle_worker_worktree",
    "trusted_project_root",
    "verify_worker_worktree",
    "worktree_is_bound",
    "worktree_layout",
    "worktree_runtime_mount",
]
