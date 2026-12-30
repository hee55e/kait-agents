"""Canonical VFS identity and path-ownership checks for Corpus mutations."""

from __future__ import annotations

import posixpath
import re
from typing import Any
from uuid import UUID

from kait_os_main.core.corpus.utils.vfs_paths import (
    infer_kind_from_imprint_type,
    normalize_optional_vfs_path,
    normalize_vfs_path,
    parent_vfs_path,
    sanitize_vfs_segment,
)
from kait_os_main.db_models.corpus import NeuralImprint
from kait_os_main.utils.json_utils import OwnedSnapshotCloneError, clone_owned_snapshot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


class CorpusVfsIdentityError(ValueError):
    """Raised when one mutation describes conflicting durable VFS identities."""


def _clone_metadata(value: Any) -> Any:
    """Clone Corpus metadata or reject values that cannot be isolated."""
    try:
        return clone_owned_snapshot(value, path="imprint_metadata")
    except OwnedSnapshotCloneError as exc:
        raise CorpusVfsIdentityError(
            f"Corpus imprint_metadata cannot be safely isolated: {exc}"
        ) from exc


def _is_canonical_vfs_name_segment(value: str) -> bool:
    """Accept one safe leaf segment while preserving ordinary internal spaces.

    Corpus names are user-facing document/folder labels, so an internal ASCII space
    is durable identity rather than a character that must be rewritten to ``-``.
    The existing sanitizer remains the authority for every other unsafe character;
    path separators, control whitespace, traversal-like dot names, and punctuation
    that would be rewritten are still rejected.
    """

    if not value or value in {".", ".."} or "/" in value or "\\" in value:
        return False
    sanitizer_equivalent = re.sub(r" +", "-", value)
    return sanitize_vfs_segment(value) == sanitizer_equivalent


def _normalize_preserving_legacy_leaf_whitespace(value: Any) -> str | None:
    """Normalize locator structure without trimming an existing legacy leaf segment."""

    if value is None:
        return None
    source = str(value or "").lstrip().replace("\\", "/")
    if not source:
        return None
    if not source.startswith("/"):
        source = "/" + source
    preserved = posixpath.normpath(source)
    if preserved == "." or preserved.startswith("/.."):
        return None
    return preserved if preserved.startswith("/") else "/" + preserved


def _metadata_path(
    metadata: dict[str, Any],
    *,
    preserve_legacy_leaf_whitespace: bool = False,
) -> str | None:
    raw_path = metadata.get("path")
    raw_vfs_path = metadata.get("vfs_path")
    path = normalize_optional_vfs_path(raw_path)
    vfs_path = normalize_optional_vfs_path(raw_vfs_path)
    if path and vfs_path and path != vfs_path:
        raise CorpusVfsIdentityError(
            f"Corpus VFS identity conflict: path={path!r} and vfs_path={vfs_path!r} differ"
        )
    canonical = path or vfs_path
    if canonical is None or not preserve_legacy_leaf_whitespace:
        return canonical

    raw_selected = raw_path if path is not None else raw_vfs_path
    return _normalize_preserving_legacy_leaf_whitespace(raw_selected) or canonical


def _existing_metadata_locator_paths(metadata: dict[str, Any]) -> set[str]:
    """Return every durable locator claimed by a legacy row without repairing it.

    An already-persisted row may contain conflicting ``path`` and ``vfs_path`` values.
    That is a hygiene finding, but it must not globally block unrelated mutations.
    Both locators remain conservatively occupied so a new mutation cannot collide
    with either interpretation of the malformed row.
    """

    paths: set[str] = set()
    for key in ("path", "vfs_path"):
        normalized = normalize_optional_vfs_path(metadata.get(key))
        if normalized is not None:
            paths.add(normalized)
    return paths


def canonicalize_create_vfs_identity(imprint_data: Any) -> Any:
    """Canonicalize explicit VFS create metadata and reject contradictions.

    Contract-less/non-VFS callers that provide none of ``path``, ``vfs_path`` or
    ``folder`` retain their legacy name-only payload. Once any VFS locator is supplied,
    ``name`` and ``folder`` must describe the same final path and the canonical metadata
    stores both ``path`` and ``folder``.
    """

    metadata = _clone_metadata(
        getattr(imprint_data, "imprint_metadata", {}) or {}
    )
    if not isinstance(metadata, dict):
        raise CorpusVfsIdentityError("Corpus imprint_metadata must be an object")
    has_vfs_locator = any(key in metadata for key in ("path", "vfs_path", "folder"))
    if not has_vfs_locator:
        return imprint_data

    raw_name = str(getattr(imprint_data, "name", "") or "")
    name = raw_name.strip()
    if not name:
        raise CorpusVfsIdentityError("Corpus VFS identity requires a non-empty name")
    if not _is_canonical_vfs_name_segment(name):
        raise CorpusVfsIdentityError(
            "Corpus VFS identity name must already be a single canonical path segment"
        )

    kind = infer_kind_from_imprint_type(getattr(imprint_data, "imprint_type", None))
    explicit_path = _metadata_path(metadata)
    raw_explicit_folder = metadata.get("folder")
    explicit_folder = normalize_optional_vfs_path(raw_explicit_folder)
    preserved_explicit_folder = _normalize_preserving_legacy_leaf_whitespace(
        raw_explicit_folder
    )
    if explicit_path is None:
        folder = explicit_folder or f"/{kind}"
        final_path = normalize_vfs_path(f"{folder.rstrip('/')}/{name}")
    else:
        final_path = explicit_path
        path_name = final_path.rsplit("/", 1)[-1]
        if path_name != name:
            raise CorpusVfsIdentityError(
                f"Corpus VFS identity conflict: name={name!r} does not match path leaf={path_name!r}"
            )
        folder = parent_vfs_path(final_path) or f"/{kind}"
        if (
            explicit_folder is not None
            and explicit_folder != folder
            and preserved_explicit_folder != folder
        ):
            raise CorpusVfsIdentityError(
                f"Corpus VFS identity conflict: folder={explicit_folder!r} does not match path parent={folder!r}"
            )

    metadata["path"] = final_path
    metadata.pop("vfs_path", None)
    metadata["folder"] = folder
    canonical_update = {"imprint_metadata": metadata}
    if raw_name != name:
        canonical_update["name"] = name
    return imprint_data.model_copy(update=canonical_update)


def canonicalize_update_vfs_identity(existing_imprint: Any, imprint_data: Any) -> Any:
    """Validate one partial update against a single coherent final VFS identity."""

    fields = set(getattr(imprint_data, "model_fields_set", set()) or set())
    if fields == {"context_projection"}:
        # Visibility changes neither claim nor rewrite a VFS locator. Legacy
        # aliases must not block the Owner from changing context visibility.
        return imprint_data

    existing_metadata = _clone_metadata(
        getattr(existing_imprint, "imprint_metadata", {}) or {}
    )
    if not isinstance(existing_metadata, dict):
        existing_metadata = {}

    explicit_name = "name" in fields
    raw_name = (
        str(getattr(imprint_data, "name", "") or "")
        if explicit_name
        else str(getattr(existing_imprint, "name", "") or "")
    )
    existing_name = str(getattr(existing_imprint, "name", "") or "")
    existing_path_alias = normalize_optional_vfs_path(existing_metadata.get("path"))
    existing_vfs_path_alias = normalize_optional_vfs_path(existing_metadata.get("vfs_path"))
    has_conflicting_legacy_aliases = bool(
        existing_path_alias
        and existing_vfs_path_alias
        and existing_path_alias != existing_vfs_path_alias
    )
    unchanged_imprint_type = (
        "imprint_type" not in fields
        or getattr(imprint_data, "imprint_type", None)
        == getattr(existing_imprint, "imprint_type", None)
    )
    autosave_fields = {"name", "content", "imprint_type", "context_projection"}
    if (
        has_conflicting_legacy_aliases
        and explicit_name
        and "imprint_metadata" not in fields
        and fields <= autosave_fields
        and raw_name == existing_name
        and unchanged_imprint_type
    ):
        # Studio autosave resubmits the unchanged name/type with content/projection.
        # This is not a VFS identity mutation. Preserve both malformed aliases
        # byte-for-byte so path ownership remains conservative until explicit repair.
        return imprint_data

    # Ordinary non-VFS partial updates remain no-ops for VFS canonicalization. A
    # malformed predecessor with two conflicting locators falls through to identity
    # validation unless the request matched one of the narrow exceptions above.
    if not ({"name", "imprint_metadata"} & fields) and not has_conflicting_legacy_aliases:
        return imprint_data

    incoming_metadata = (
        _clone_metadata(getattr(imprint_data, "imprint_metadata", None))
        if "imprint_metadata" in fields
        else _clone_metadata(existing_metadata)
    )
    if incoming_metadata is None:
        incoming_metadata = {}
    if not isinstance(incoming_metadata, dict):
        raise CorpusVfsIdentityError("Corpus imprint_metadata must be an object")

    has_existing_vfs = any(key in existing_metadata for key in ("path", "vfs_path", "folder"))
    has_incoming_vfs = any(key in incoming_metadata for key in ("path", "vfs_path", "folder"))
    if not has_existing_vfs and not has_incoming_vfs:
        return imprint_data

    name = raw_name.strip() if explicit_name else raw_name
    if not name and not explicit_name:
        # Legacy/test-shaped durable rows may omit ``name`` while retaining a valid
        # path. Deriving the unchanged identity from that path is coherent; an
        # explicitly empty name remains invalid and is never silently repaired.
        fallback_path = _metadata_path(incoming_metadata) or _metadata_path(existing_metadata)
        if fallback_path is not None:
            name = fallback_path.rsplit("/", 1)[-1]
    if not name:
        raise CorpusVfsIdentityError("Corpus VFS identity requires a non-empty name")

    existing_path = _metadata_path(existing_metadata)
    incoming_path = _metadata_path(incoming_metadata)
    if not _is_canonical_vfs_name_segment(name):
        existing_name = str(getattr(existing_imprint, "name", "") or "")
        preserved_existing_path = _metadata_path(
            existing_metadata,
            preserve_legacy_leaf_whitespace=True,
        )
        preserved_incoming_path = _metadata_path(
            incoming_metadata,
            preserve_legacy_leaf_whitespace=True,
        )
        preserves_existing_legacy_name = (
            not explicit_name
            and name == existing_name
            and preserved_existing_path is not None
            and preserved_existing_path.rsplit("/", 1)[-1] == name
            and (
                preserved_incoming_path is None
                or preserved_incoming_path.rsplit("/", 1)[-1] == name
            )
        )
        if not preserves_existing_legacy_name:
            raise CorpusVfsIdentityError(
                "Corpus VFS identity name must already be a single canonical path segment"
            )
        existing_path = preserved_existing_path
        incoming_path = preserved_incoming_path

    imprint_type = (
        getattr(imprint_data, "imprint_type", None)
        if "imprint_type" in fields
        else getattr(existing_imprint, "imprint_type", None)
    )
    kind = infer_kind_from_imprint_type(imprint_type)
    final_path = incoming_path
    raw_explicit_folder = incoming_metadata.get("folder")
    explicit_folder = normalize_optional_vfs_path(raw_explicit_folder)
    preserved_explicit_folder = _normalize_preserving_legacy_leaf_whitespace(
        raw_explicit_folder
    )

    if explicit_name and "imprint_metadata" not in fields:
        # A name-only update is an unambiguous rename request. Preserve the current
        # parent/root while deriving the new leaf centrally so direct command callers
        # cannot persist name/path drift.
        folder = (parent_vfs_path(existing_path) if existing_path else None) or f"/{kind}"
        final_path = normalize_vfs_path(f"{folder.rstrip('/')}/{name}")
        explicit_folder = None
    elif final_path is None:
        if existing_path is not None and not explicit_name and explicit_folder is None:
            final_path = existing_path
        else:
            folder = explicit_folder or (
                parent_vfs_path(existing_path) if existing_path else None
            ) or f"/{kind}"
            final_path = normalize_vfs_path(f"{folder.rstrip('/')}/{name}")
    path_name = final_path.rsplit("/", 1)[-1]
    if path_name != name:
        raise CorpusVfsIdentityError(
            f"Corpus VFS identity conflict: name={name!r} does not match path leaf={path_name!r}"
        )
    folder = parent_vfs_path(final_path) or f"/{kind}"
    if (
        explicit_folder is not None
        and explicit_folder != folder
        and preserved_explicit_folder != folder
    ):
        raise CorpusVfsIdentityError(
            f"Corpus VFS identity conflict: folder={explicit_folder!r} does not match path parent={folder!r}"
        )

    incoming_metadata["path"] = final_path
    incoming_metadata.pop("vfs_path", None)
    incoming_metadata["folder"] = folder
    canonical_update = {"imprint_metadata": incoming_metadata}
    if explicit_name and raw_name != name:
        canonical_update["name"] = name
    return imprint_data.model_copy(update=canonical_update)


def canonical_vfs_path_for_data(imprint_data: Any) -> str | None:
    metadata = getattr(imprint_data, "imprint_metadata", None)
    if not isinstance(metadata, dict):
        return None
    return _metadata_path(metadata)


async def assert_corpus_vfs_path_ownership(
    db: AsyncSession,
    *,
    user_id: UUID,
    processor_id: UUID,
    path_by_imprint_id: dict[UUID, str],
) -> None:
    """Reject duplicate final paths after the caller holds the partition lock."""

    normalized_by_id = {
        imprint_id: normalize_vfs_path(path)
        for imprint_id, path in path_by_imprint_id.items()
        if isinstance(imprint_id, UUID) and normalize_optional_vfs_path(path)
    }
    seen: dict[str, UUID] = {}
    for imprint_id, path in normalized_by_id.items():
        owner = seen.get(path)
        if owner is not None and owner != imprint_id:
            raise CorpusVfsIdentityError(
                f"Corpus VFS path is targeted by multiple imprints: {path}"
            )
        seen[path] = imprint_id
    if not seen:
        return

    result = await db.execute(
        select(NeuralImprint.imprint_id, NeuralImprint.imprint_metadata).where(
            NeuralImprint.user_id == user_id,
            NeuralImprint.processor_id == processor_id,
        )
    )
    moving_ids = set(normalized_by_id)
    for imprint_id, metadata in result.all():
        if imprint_id in moving_ids or not isinstance(metadata, dict):
            continue
        for existing_path in _existing_metadata_locator_paths(metadata):
            if existing_path in seen:
                raise CorpusVfsIdentityError(
                    f"Corpus VFS path already belongs to another imprint: {existing_path}"
                )


__all__ = [
    "CorpusVfsIdentityError",
    "assert_corpus_vfs_path_ownership",
    "canonical_vfs_path_for_data",
    "canonicalize_create_vfs_identity",
    "canonicalize_update_vfs_identity",
]
