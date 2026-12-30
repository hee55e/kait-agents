"""Owner-gated promotion of an inert quarantine deposit into the user Skill library.

``management.py`` stops at the quarantine deposit and never writes a discovery
root. This module is the explicit owner action that follows: it re-verifies the
immutable deposit, restores the portable markers, and materializes the package
under ``~/.kait/skills/<name>`` so the ordinary catalog can discover it.

Invariants
----------
1. Only inert text packages are promoted. A deposit file that is not inert
   text, or whose digest no longer matches the manifest, fails closed.
2. The target is always the user library root. The package name is the
   validated portable name recorded in the deposit manifest, never a
   caller-supplied path.
3. Promotion never overwrites an existing package. Identical content is
   idempotent (``already_promoted``); different content is a conflict.
4. Promotion writes no database row, binds no processor and grants no model
   admission. The caller owns the owner-review grant and binding that follow.
5. The inert classification is a mechanical file/format gate, not a safety
   verdict. Every result carries ``safety_verdict="not_assessed"``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

from kait_os_main.core.skills.contracts import (
    SkillSourceKind,
    creator_label_from_source,
    normalize_portable_skill_name,
)
from kait_os_main.core.skills.file_sources import (
    SKILL_AUTHORSHIP_META_FILE_NAME,
    load_skill_file,
)
from kait_os_main.core.skills.management import (
    SAFETY_VERDICT_NOT_ASSESSED,
    SkillManagementError,
    _QUARANTINE_PAYLOAD_DIR,
    _classify_member,
    _load_deposit_manifest,
    _owner_scope,
    _quarantine_root,
    _quarantined_relative_path,
    _reject_linked_path,
    _require_deposit_id,
)

_PROMOTION_RECEIPT_SCHEMA = "kait.skill_promotion_receipt.v1"
_PROMOTION_RECEIPT_DIR = ".kait-skill-install-receipts"
_USER_LIBRARY_DIR = ".kait"


def _user_library_root(home: Path) -> Path:
    return home / _USER_LIBRARY_DIR / "skills"


def _promotion_error(message: str, code: str) -> SkillManagementError:
    return SkillManagementError(message, code)


def _safe_source_path(value: object) -> PurePosixPath:
    text = str(value or "").strip()
    path = PurePosixPath(text)
    if not text or path.is_absolute() or ".." in path.parts or "\\" in text:
        raise _promotion_error(
            "Quarantine deposit recorded an unsafe package path.",
            "skill_quarantine_integrity_failed",
        )
    return path


def _verified_package_files(deposit_dir: Path, skill_entry: dict[str, Any]) -> dict[str, bytes]:
    """Read every recorded file, re-check its digest, and require inert text."""
    rows = skill_entry.get("files")
    if not isinstance(rows, list) or not rows:
        raise _promotion_error(
            "Quarantine deposit recorded no package files.",
            "skill_quarantine_integrity_failed",
        )
    files: dict[str, bytes] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise _promotion_error(
                "Quarantine deposit manifest is malformed.",
                "skill_quarantine_integrity_failed",
            )
        source_path = _safe_source_path(row.get("source_path"))
        stored = str(row.get("path") or "")
        if stored != _quarantined_relative_path(source_path.as_posix()):
            raise _promotion_error(
                "Quarantine deposit path does not match its recorded name.",
                "skill_quarantine_integrity_failed",
            )
        candidate = deposit_dir / _QUARANTINE_PAYLOAD_DIR / str(skill_entry.get("name") or "") / PurePosixPath(stored)
        _reject_linked_path(candidate, error_code="skill_quarantine_integrity_failed")
        try:
            payload = candidate.read_bytes()
        except OSError as exc:
            raise _promotion_error(
                "Quarantined file could not be read.",
                "skill_quarantine_deposit_missing",
            ) from exc
        if hashlib.sha256(payload).hexdigest() != row.get("sha256"):
            raise _promotion_error(
                "Quarantined file content no longer matches its recorded digest.",
                "skill_quarantine_integrity_failed",
            )
        inert, _reason = _classify_member(source_path.as_posix(), payload)
        if not inert:
            raise _promotion_error(
                "Only inert text packages can be promoted into the Skill library.",
                "skill_promotion_not_inert",
            )
        files[source_path.as_posix()] = payload
    if "SKILL.md" not in files:
        raise _promotion_error(
            "Quarantine deposit has no portable SKILL.md marker.",
            "skill_quarantine_integrity_failed",
        )
    return files


def _package_digest(files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for relative in sorted(files):
        digest.update(relative.encode("utf-8"))
        digest.update(b"\n")
        digest.update(hashlib.sha256(files[relative]).hexdigest().encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _existing_package_matches(target: Path, files: dict[str, bytes]) -> bool:
    if not target.is_dir():
        return False
    try:
        _reject_linked_path(target, error_code="skill_promotion_conflict")
    except SkillManagementError:
        return False
    on_disk: dict[str, bytes] = {}
    for current, _dirs, names in os.walk(target):
        for name in names:
            path = Path(current) / name
            relative = path.relative_to(target).as_posix()
            if relative == SKILL_AUTHORSHIP_META_FILE_NAME:
                # KAIT's own authorship sidecar is written by promotion, not
                # carried by the deposit; it never decides package identity.
                continue
            try:
                on_disk[relative] = path.read_bytes()
            except OSError:
                return False
    return on_disk == files


def _authorship_sidecar(
    manifest: dict[str, Any],
    *,
    promoted_by: dict[str, object] | None,
) -> bytes:
    """Authorship sidecar for a promoted package: locator and creator apart.

    The repository URL is provenance. The creator is a readable label derived
    from it, so the catalog never shows a URL where a creator belongs.
    """
    source = str(manifest.get("source") or "").strip() or None
    label = creator_label_from_source(source) or "Unknown creator"
    installed_by: dict[str, object] | None = None
    if isinstance(promoted_by, dict):
        installed_by = {
            "kind": str(promoted_by.get("kind") or "unknown"),
            "id": promoted_by.get("id"),
            "display_name": str(promoted_by.get("display_name") or "Unknown installer"),
        }
    payload = {
        "schema": "kait.skill_authorship.v1",
        "authorship": {
            "creation_origin": "external_imported",
            "creator": {"kind": "external", "id": None, "display_name": label},
            "last_modified_by": None,
            "installed_by": installed_by,
            "verified": False,
        },
        "provenance": {
            "source": source,
            "source_url": manifest.get("source_url"),
            "source_revision": manifest.get("source_revision"),
            "archive_sha256": manifest.get("archive_sha256"),
        },
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


def _write_authorship_sidecar(target: Path, sidecar: bytes) -> None:
    sidecar_path = target / SKILL_AUTHORSHIP_META_FILE_NAME
    _reject_linked_path(sidecar_path, error_code="skill_promotion_root_unsafe")
    if sidecar_path.exists():
        return
    with sidecar_path.open("xb") as handle:
        handle.write(sidecar)


def _write_promotion_receipt(
    home: Path,
    *,
    deposit_id: str,
    skill_name: str,
    package_digest: str,
    file_count: int,
    total_bytes: int,
    promoted_by: dict[str, object] | None,
) -> None:
    directory = _user_library_root(home) / _PROMOTION_RECEIPT_DIR
    directory.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{deposit_id}:{skill_name}".encode("utf-8")).hexdigest()[:16]
    payload = {
        "schema": _PROMOTION_RECEIPT_SCHEMA,
        "promoted_at_unix": int(time.time()),
        "deposit_id": deposit_id,
        "skill_name": skill_name,
        "package_sha256": package_digest,
        "file_count": file_count,
        "total_bytes": total_bytes,
        "promoted_by": promoted_by,
    }
    (directory / f"{key}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def promote_quarantined_skill(
    deposit_id: str,
    *,
    owner_id: str,
    skill_name: str,
    user_home: Path | str | None = None,
    promoted_by: dict[str, object] | None = None,
) -> dict[str, Any]:
    """Materialize one inert quarantined package as a user Skill package.

    The deposit stays immutable; promotion copies verified bytes into the user
    library. Nothing is granted or bound here.
    """
    try:
        portable = normalize_portable_skill_name(str(skill_name or "").strip())
    except ValueError as exc:
        raise _promotion_error(
            "Promoted Skill name must be a portable package name.",
            "skill_promotion_name_invalid",
        ) from exc
    home = Path(user_home).expanduser().resolve() if user_home is not None else Path.home().resolve()
    deposit = _require_deposit_id(deposit_id)
    deposit_dir = _quarantine_root(home) / _owner_scope(owner_id) / deposit
    if not deposit_dir.is_dir():
        raise _promotion_error(
            "Quarantine deposit was not found for this owner.",
            "skill_quarantine_deposit_missing",
        )
    _reject_linked_path(deposit_dir, error_code="skill_quarantine_deposit_missing")
    manifest = _load_deposit_manifest(deposit_dir)
    skill_entry = next(
        (item for item in manifest.get("skills") or []
         if isinstance(item, dict) and item.get("name") == portable),
        None,
    )
    if skill_entry is None:
        raise _promotion_error(
            "Requested Skill is not part of this quarantine deposit.",
            "skill_quarantine_skill_missing",
        )
    files = _verified_package_files(deposit_dir, skill_entry)
    digest = _package_digest(files)
    total_bytes = sum(len(payload) for payload in files.values())
    sidecar = _authorship_sidecar(manifest, promoted_by=promoted_by)

    root = _user_library_root(home)
    _reject_linked_path(root, error_code="skill_promotion_root_unsafe")
    root.mkdir(parents=True, exist_ok=True)
    target = root / portable
    _reject_linked_path(target, error_code="skill_promotion_root_unsafe")

    status = "promoted"
    if target.exists():
        if not _existing_package_matches(target, files):
            raise _promotion_error(
                "A different Skill package already occupies this name; promotion never replaces it.",
                "skill_promotion_conflict",
            )
        status = "already_promoted"
    else:
        transaction = Path(tempfile.mkdtemp(prefix="kait-skill-promote-", dir=str(root)))
        try:
            for relative, payload in files.items():
                destination = transaction / PurePosixPath(relative)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with destination.open("xb") as handle:
                    handle.write(payload)
            with (transaction / SKILL_AUTHORSHIP_META_FILE_NAME).open("xb") as handle:
                handle.write(sidecar)
            try:
                os.rename(transaction, target)
            except OSError as exc:
                if target.exists() and _existing_package_matches(target, files):
                    status = "already_promoted"
                else:
                    raise _promotion_error(
                        "Promoted Skill package could not be committed atomically.",
                        "skill_promotion_commit_failed",
                    ) from exc
        finally:
            if transaction.exists():
                shutil.rmtree(transaction, ignore_errors=True)
    if status == "already_promoted":
        _write_authorship_sidecar(target, sidecar)

    try:
        loaded = load_skill_file(
            target / "SKILL.md",
            source_kind=SkillSourceKind.USER,
            skills_root=root,
            standard_strict=True,
        )
    except Exception as exc:  # noqa: BLE001 - any load failure must fail closed
        raise _promotion_error(
            "Promoted package did not load as a portable Skill.",
            "skill_promotion_invalid",
        ) from exc
    if loaded.name != portable:
        raise _promotion_error(
            "Promoted package name did not match its directory.",
            "skill_promotion_invalid",
        )

    _write_promotion_receipt(
        home,
        deposit_id=deposit,
        skill_name=portable,
        package_digest=digest,
        file_count=len(files),
        total_bytes=total_bytes,
        promoted_by=promoted_by,
    )
    return {
        "success": True,
        "status": status,
        "promoted_skill_name": portable,
        "promotion_file_count": len(files),
        "promotion_total_bytes": total_bytes,
        "package_sha256": digest,
        "discoverable": True,
        "promotion_required": False,
        "snapshot_refresh_required": True,
        "safety_verdict": SAFETY_VERDICT_NOT_ASSESSED,
    }


__all__ = ["promote_quarantined_skill"]
