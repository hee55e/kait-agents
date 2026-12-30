"""Request-scoped Skill manifest snapshot.

This mirrors request-scoped UTCP manual handling: conversation preflight loads
user-owned Skill manifests once, and filters/tool handlers consume the same
snapshot for model exposure and invocation resolution.
"""

from __future__ import annotations

import asyncio

from contextvars import ContextVar
from hashlib import sha256
from collections.abc import Iterable
from typing import Any
from uuid import UUID

from kait_os_main.core.skills.catalog_index import skill_catalog_index_service
from kait_os_main.core.skills.contracts import SkillManifest, normalize_skill_name
from kait_os_main.core.skills.file_sources import (
    discover_workspace_skill_roots,
    load_managed_skill_manifests,
    load_project_skill_manifests,
    load_system_skill_manifests,
    load_user_file_skill_manifests,
)
from kait_os_main.core.skills.mcp_conversion import load_mcp_skill_manifests_from_metadata
from kait_os_main.core.skills.resolver import SkillResolutionConflict, resolve_skill_manifests
from kait_os_main.crud.user.crud_user_skills import get_active_user_skill_manifests

_REQUEST_SKILL_MANIFESTS: ContextVar[dict[str, SkillManifest] | None] = ContextVar(
    "kait_request_skill_manifests", default=None
)
_REQUEST_SKILL_MANIFEST_CONFLICTS: ContextVar[tuple[dict[str, Any], ...]] = ContextVar(
    "kait_request_skill_manifest_conflicts", default=()
)


class SkillManifestSnapshotError(ValueError):
    """Invalid request-scoped Skill manifest snapshot."""

    error_code = "skill_snapshot_invalid"


class SkillManifestSnapshotMissingError(SkillManifestSnapshotError):
    """Request-scoped Skill manifest snapshot was not available."""

    error_code = "skill_snapshot_missing"


def _coerce_skill_manifest_snapshot_item(raw_manifest: Any, *, label: str) -> SkillManifest:
    try:
        return raw_manifest if isinstance(raw_manifest, SkillManifest) else SkillManifest.model_validate(raw_manifest)
    except Exception as exc:
        message = str(exc).splitlines()[0] if str(exc).strip() else exc.__class__.__name__
        raise SkillManifestSnapshotError(f"Invalid Skill manifest snapshot item at {label}: {message}") from exc


def coerce_skill_manifest_snapshot(
    raw_snapshot: Any,
    *,
    source: str = "skill_manifest_snapshot",
) -> dict[str, SkillManifest]:
    """Validate and normalize a request-scoped Skill manifest snapshot.

    The snapshot is the shared contract between model-facing catalog disclosure
    and invoke_skill execution. Invalid or ambiguous snapshots must fail closed
    instead of falling back to live sources that the model did not see.
    """
    if raw_snapshot in (None, "", [], {}):
        return {}

    manifests: dict[str, SkillManifest] = {}
    if isinstance(raw_snapshot, dict):
        iterator = raw_snapshot.items()
        for raw_name, raw_manifest in iterator:
            label = f"{source}.{raw_name}"
            manifest = _coerce_skill_manifest_snapshot_item(raw_manifest, label=label)
            try:
                key_name = normalize_skill_name(str(raw_name))
            except ValueError as exc:
                raise SkillManifestSnapshotError(f"Invalid Skill manifest snapshot key at {label}: {exc}") from exc
            if key_name != manifest.name:
                raise SkillManifestSnapshotError(
                    f"Skill manifest snapshot key/name mismatch at {label}: key={key_name} manifest={manifest.name}"
                )
            if manifest.name in manifests:
                raise SkillManifestSnapshotError(f"Duplicate Skill manifest snapshot entry: {manifest.name}")
            manifests[manifest.name] = manifest
        return manifests

    if isinstance(raw_snapshot, list):
        for index, raw_manifest in enumerate(raw_snapshot):
            label = f"{source}[{index}]"
            manifest = _coerce_skill_manifest_snapshot_item(raw_manifest, label=label)
            if manifest.name in manifests:
                raise SkillManifestSnapshotError(f"Duplicate Skill manifest snapshot entry: {manifest.name}")
            manifests[manifest.name] = manifest
        return manifests

    raise SkillManifestSnapshotError(
        f"Skill manifest snapshot must be a dict or list, got {type(raw_snapshot).__name__}"
    )


def coerce_skill_manifest_conflicts(
    raw_conflicts: Any,
    *,
    source: str = "skill_manifest_conflicts",
) -> list[dict[str, Any]]:
    """Validate same-priority Skill name conflict diagnostics.

    Conflicts are part of the same request-scoped Skill catalog snapshot. They
    must survive async/tool-context boundaries so omitted conflicting skills do
    not degrade into misleading "missing skill" failures.
    """
    if raw_conflicts in (None, ""):
        return []
    if isinstance(raw_conflicts, (list, tuple)) and not raw_conflicts:
        return []
    if not isinstance(raw_conflicts, (list, tuple)):
        raise SkillManifestSnapshotError(
            f"Skill manifest conflicts must be a list, got {type(raw_conflicts).__name__}"
        )

    conflicts: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for index, raw_conflict in enumerate(raw_conflicts):
        label = f"{source}[{index}]"
        if isinstance(raw_conflict, SkillResolutionConflict):
            raw_name = raw_conflict.name
            raw_priority = raw_conflict.priority
            raw_sources = raw_conflict.sources
        elif isinstance(raw_conflict, dict):
            raw_name = raw_conflict.get("name")
            raw_priority = raw_conflict.get("priority")
            raw_sources = raw_conflict.get("sources")
        else:
            raise SkillManifestSnapshotError(
                f"Invalid Skill manifest conflict item at {label}: got {type(raw_conflict).__name__}"
            )

        try:
            name = normalize_skill_name(str(raw_name))
        except ValueError as exc:
            raise SkillManifestSnapshotError(f"Invalid Skill manifest conflict name at {label}: {exc}") from exc
        if name in seen_names:
            raise SkillManifestSnapshotError(f"Duplicate Skill manifest conflict entry: {name}")
        seen_names.add(name)

        try:
            priority = int(raw_priority)
        except (TypeError, ValueError) as exc:
            raise SkillManifestSnapshotError(f"Invalid Skill manifest conflict priority at {label}: {raw_priority}") from exc

        if isinstance(raw_sources, str) or not isinstance(raw_sources, (list, tuple)):
            raise SkillManifestSnapshotError(f"Invalid Skill manifest conflict sources at {label}: expected list")
        sources = tuple(str(source_item).strip() for source_item in raw_sources if str(source_item).strip())
        if len(sources) < 2:
            raise SkillManifestSnapshotError(f"Invalid Skill manifest conflict sources at {label}: expected 2+ sources")

        conflicts.append(
            {
                "name": name,
                "priority": priority,
                "sources": list(sources),
            }
        )

    return conflicts


def clear_request_skill_manifests() -> None:
    _REQUEST_SKILL_MANIFESTS.set(None)
    _REQUEST_SKILL_MANIFEST_CONFLICTS.set(())


def set_request_skill_manifests(manifests: dict[str, SkillManifest | dict[str, Any]]) -> None:
    _REQUEST_SKILL_MANIFESTS.set(coerce_skill_manifest_snapshot(manifests, source="request_skill_manifests"))
    _REQUEST_SKILL_MANIFEST_CONFLICTS.set(())


def has_request_skill_manifest_snapshot() -> bool:
    """Return whether preflight initialized the request snapshot, even when empty."""
    return _REQUEST_SKILL_MANIFESTS.get(None) is not None


def get_request_skill_manifests() -> dict[str, SkillManifest]:
    return dict(_REQUEST_SKILL_MANIFESTS.get(None) or {})


def body_excluded_skill_manifest_fingerprint(manifest: SkillManifest) -> str:
    """Fingerprint Skill metadata without the body payload.

    Catalog/preflight cache keys should change when frontmatter/source metadata
    changes, but they must not hash or carry the full SKILL.md body. Invocation
    loads and validates the selected original body lazily.
    """
    payload = manifest.model_dump(mode="json")
    payload.pop("body", None)
    return sha256(repr(_stable_jsonish(payload)).encode("utf-8")).hexdigest()


def body_excluded_skill_manifest_snapshot_fingerprint(manifests: dict[str, SkillManifest]) -> str:
    payload = {
        name: body_excluded_skill_manifest_fingerprint(manifest)
        for name, manifest in sorted(manifests.items())
    }
    return sha256(repr(payload).encode("utf-8")).hexdigest()


def build_request_skill_filter_params() -> dict[str, Any]:
    """Serialize the authoritative request snapshot for graph/context handoff.

    Snapshot presence is independent from catalog size: an initialized empty
    snapshot is valid preflight output and must not collapse into "missing".
    """
    manifests = get_request_skill_manifests()
    conflicts = get_request_skill_manifest_conflicts()
    if not has_request_skill_manifest_snapshot():
        return {"skill_manifest_conflicts": conflicts} if conflicts else {}
    return {
        "skill_manifest_snapshot": {
            name: manifest.model_dump(mode="json")
            for name, manifest in manifests.items()
        },
        "skill_manifest_conflicts": conflicts,
        "skill_manifest_snapshot_fingerprint": body_excluded_skill_manifest_snapshot_fingerprint(manifests),
    }


def _stable_jsonish(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _stable_jsonish(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_stable_jsonish(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_stable_jsonish(item) for item in value)
    return value


def set_request_skill_manifest_conflicts(conflicts: Any) -> None:
    normalized = coerce_skill_manifest_conflicts(conflicts, source="request_skill_manifest_conflicts")
    _REQUEST_SKILL_MANIFEST_CONFLICTS.set(tuple(dict(conflict) for conflict in normalized))


def get_request_skill_manifest_conflicts() -> list[dict[str, Any]]:
    return [
        {
            "name": conflict["name"],
            "priority": conflict["priority"],
            "sources": list(conflict["sources"]),
        }
        for conflict in _REQUEST_SKILL_MANIFEST_CONFLICTS.get(())
    ]


async def merge_user_skill_manifests(
    *,
    db: Any,
    user_id: UUID | str | None,
    include_body: bool = False,
    request_metadata: dict[str, Any] | None = None,
    required: bool = True,
    allowed_skill_names: Iterable[str] | None = None,
) -> int:
    """Load Skill manifests into the request-scoped snapshot when bound.

    Skill snapshots are runtime binding snapshots, not storage inventory. When
    no execution-path ProcessorUnit exposes the Skill surface, callers pass
    ``required=False`` and the request remains fail-closed with no snapshot.
    ``allowed_skill_names=None`` preserves the existing all-skill catalog
    behavior for enabled profiles whose allowlist is empty.
    """
    if not required:
        clear_request_skill_manifests()
        return 0

    # Preflight is metadata-only. Reuse the process-local stat-identity index so
    # every turn does not re-parse hundreds of unchanged user/project SKILL.md
    # files. Invocation still revalidates and loads the selected original body.
    if not include_body:
        user_manifests: dict[str, SkillManifest] = {}
        if user_id:
            user_manifests = await get_active_user_skill_manifests(
                db,
                user_id,
                include_body=False,
                allowed_skill_names=allowed_skill_names,
            )
        # File discovery/stat verification is synchronous filesystem work. Keep
        # a cold or invalidated catalog from blocking every coroutine in the ARQ
        # worker event loop; the catalog service itself serializes cache mutation.
        snapshot = await asyncio.to_thread(
            skill_catalog_index_service.get_snapshot,
            metadata=request_metadata,
            user_file_home=None,
            user_manifests=tuple(user_manifests.values()),
            allowed_skill_names=allowed_skill_names,
        )
        all_manifests = list(snapshot.skills.values())
        indexed_conflicts = list(snapshot.conflicts)
        mcp_manifests = load_mcp_skill_manifests_from_metadata(request_metadata, include_body=False)
        if allowed_skill_names is not None:
            allowed = _normalize_allowed_skill_names(allowed_skill_names)
            mcp_manifests = [manifest for manifest in mcp_manifests if manifest.name in allowed]
        all_manifests.extend(mcp_manifests)
    else:
        all_manifests = []
        all_manifests.extend(
            load_managed_skill_manifests(
                request_metadata,
                include_body=True,
                allowed_skill_names=allowed_skill_names,
            )
        )
        all_manifests.extend(
            load_system_skill_manifests(
                include_body=True,
                allowed_skill_names=allowed_skill_names,
            )
        )
        all_manifests.extend(
            load_project_skill_manifests(
                discover_workspace_skill_roots(request_metadata),
                include_body=True,
                allowed_skill_names=allowed_skill_names,
            )
        )
        mcp_manifests = load_mcp_skill_manifests_from_metadata(request_metadata, include_body=True)
        if allowed_skill_names is not None:
            allowed = _normalize_allowed_skill_names(allowed_skill_names)
            mcp_manifests = [manifest for manifest in mcp_manifests if manifest.name in allowed]
        all_manifests.extend(mcp_manifests)
        if user_id:
            all_manifests.extend(
                load_user_file_skill_manifests(
                    include_body=True,
                    allowed_skill_names=allowed_skill_names,
                )
            )
            user_manifests = await get_active_user_skill_manifests(
                db,
                user_id,
                include_body=True,
                allowed_skill_names=allowed_skill_names,
            )
            all_manifests.extend(user_manifests.values())

    resolved = resolve_skill_manifests(all_manifests)
    # Legacy disclosure and preloads must not bypass the model admission policy.
    visible = resolved.skills
    if user_id and db is not None:
        from kait_os_main.core.skills.admission import filter_library

        # Only an explicit processor binding is the owner's own grant. An empty
        # allowlist ("all Skills") is not an explicit per-Skill act, so those
        # Skills still need a distribution pin or an exact revision grant.
        bound = _normalize_allowed_skill_names(allowed_skill_names) if allowed_skill_names is not None else None
        visible = await filter_library(db, UUID(str(user_id)), visible, for_model=True, bound_names=bound)
        # Conflict diagnostics include unreviewed names and paths. Winners already omit them.
        set_request_skill_manifest_conflicts([])
        set_request_skill_manifests(visible)
        return len(visible)
    set_request_skill_manifests(visible)
    if not include_body:
        combined_conflicts: list[dict[str, object] | SkillResolutionConflict] = [
            *indexed_conflicts,
            *resolved.conflicts,
        ]
        set_request_skill_manifest_conflicts(combined_conflicts)
    else:
        set_request_skill_manifest_conflicts(resolved.conflicts)
    return len(visible)


def _normalize_allowed_skill_names(allowed_skill_names: Iterable[str]) -> set[str]:
    allowed: set[str] = set()
    for raw_name in allowed_skill_names:
        try:
            allowed.add(normalize_skill_name(str(raw_name)))
        except ValueError:
            continue
    return allowed
