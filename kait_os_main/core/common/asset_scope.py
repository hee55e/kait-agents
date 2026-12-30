"""Asset root-scope and gallery isolation helpers.

This module is a small Layer-0 contract helper: it defines stable vocabulary and
read predicates only. Storage services still own persistence and Gallery still
owns read projection.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import Literal, NotRequired, TypedDict


class AssetRole(str, Enum):
    GALLERY_ITEM = "gallery_item"
    PROFILE_IMAGE = "profile_image"
    CONNECTOR_ICON = "connector_icon"
    ATTACHMENT = "attachment"
    GENERATED_OUTPUT = "generated_output"
    BROWSER_CAPTURE = "browser_capture"
    DERIVATIVE = "derivative"
    INTERNAL_CACHE = "internal_cache"


class AssetVisibility(str, Enum):
    PRIVATE_USER = "private_user"
    AI_SCOPED = "ai_scoped"
    SESSION_SCOPED = "session_scoped"
    PROJECT_SCOPED = "project_scoped"
    SHARED = "shared"
    SYSTEM = "system"
    LEGACY_UNSCOPED = "legacy_unscoped"


class AssetScopeKind(str, Enum):
    USER = "user"
    AI = "ai"
    SESSION = "session"
    PROJECT = "project"
    SYSTEM = "system"
    LEGACY_UNSCOPED = "legacy_unscoped"


AssetRoleValue = Literal[
    "gallery_item",
    "profile_image",
    "connector_icon",
    "attachment",
    "generated_output",
    "browser_capture",
    "derivative",
    "internal_cache",
]
AssetVisibilityValue = Literal[
    "private_user",
    "ai_scoped",
    "session_scoped",
    "project_scoped",
    "shared",
    "system",
    "legacy_unscoped",
]
AssetScopeKindValue = Literal["user", "ai", "session", "project", "system", "legacy_unscoped"]


class AssetScopeMetadata(TypedDict):
    schema_version: Literal[2]
    owner_user_id: str | None
    owner_ai_instance_id: str | None
    created_by_ai_instance_id: str | None
    session_id: str | None
    project_id: str | None
    source_execution_id: str | None
    asset_role: AssetRoleValue
    visibility: AssetVisibilityValue
    scope_kind: AssetScopeKindValue


class AssetMetadata(AssetScopeMetadata, total=False):
    # Legacy and caller-owned metadata fields inspected by visibility helpers.
    tags: NotRequired[object]
    title: NotRequired[object]
    description: NotRequired[object]


_LEGACY_PROFILE_TAGS = {
    "__profile_image__",
    "__ai_profile_image__",
    "__connector_icon__",
    "profile",
}
_LEGACY_PROFILE_DESCRIPTIONS = {
    "user profile image",
    "ai profile image",
    "mcp connector icon",
}
_GALLERY_HIDDEN_INTERNAL_ROLES = {
    AssetRole.PROFILE_IMAGE.value,
    AssetRole.CONNECTOR_ICON.value,
    AssetRole.INTERNAL_CACHE.value,
    AssetRole.DERIVATIVE.value,
}


def normalize_scope_id(value: object) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None


def _normalize_enum_value(value: object, enum_cls: type[Enum], default: str) -> str:
    if isinstance(value, enum_cls):
        return str(value.value)
    candidate = str(value or "").strip()
    if not candidate:
        return default
    allowed = {str(item.value) for item in enum_cls}
    return candidate if candidate in allowed else default


def _normalize_asset_role(value: object) -> AssetRoleValue:
    normalized = _normalize_enum_value(value, AssetRole, AssetRole.GALLERY_ITEM.value)
    if normalized == "profile_image":
        return "profile_image"
    if normalized == "connector_icon":
        return "connector_icon"
    if normalized == "attachment":
        return "attachment"
    if normalized == "generated_output":
        return "generated_output"
    if normalized == "browser_capture":
        return "browser_capture"
    if normalized == "derivative":
        return "derivative"
    if normalized == "internal_cache":
        return "internal_cache"
    return "gallery_item"


def _normalize_asset_visibility(value: object, *, default: AssetVisibilityValue) -> AssetVisibilityValue:
    normalized = _normalize_enum_value(value, AssetVisibility, default)
    if normalized == "ai_scoped":
        return "ai_scoped"
    if normalized == "session_scoped":
        return "session_scoped"
    if normalized == "project_scoped":
        return "project_scoped"
    if normalized == "shared":
        return "shared"
    if normalized == "system":
        return "system"
    if normalized == "legacy_unscoped":
        return "legacy_unscoped"
    return "private_user"


def _normalize_asset_scope_kind(value: object, *, default: AssetScopeKindValue) -> AssetScopeKindValue:
    normalized = _normalize_enum_value(value, AssetScopeKind, default)
    if normalized == "ai":
        return "ai"
    if normalized == "session":
        return "session"
    if normalized == "project":
        return "project"
    if normalized == "system":
        return "system"
    if normalized == "legacy_unscoped":
        return "legacy_unscoped"
    return "user"


def build_asset_scope_metadata(
    *,
    owner_user_id: object | None = None,
    owner_ai_instance_id: object | None = None,
    created_by_ai_instance_id: object | None = None,
    session_id: object | None = None,
    project_id: object | None = None,
    source_execution_id: object | None = None,
    asset_role: AssetRole | str = AssetRole.GALLERY_ITEM,
    visibility: AssetVisibility | str | None = None,
    scope_kind: AssetScopeKind | str | None = None,
) -> AssetScopeMetadata:
    owner_user = normalize_scope_id(owner_user_id)
    owner_ai = normalize_scope_id(owner_ai_instance_id)
    created_by_ai = normalize_scope_id(created_by_ai_instance_id)
    session = normalize_scope_id(session_id)
    project = normalize_scope_id(project_id)
    execution = normalize_scope_id(source_execution_id)

    role: AssetRoleValue = _normalize_asset_role(asset_role)

    if visibility is None:
        if owner_ai:
            resolved_visibility: AssetVisibilityValue = "ai_scoped"
        elif owner_user:
            resolved_visibility = "private_user"
        else:
            resolved_visibility = "legacy_unscoped"
    else:
        resolved_visibility = _normalize_asset_visibility(
            visibility,
            default="private_user" if owner_user else "legacy_unscoped",
        )

    if scope_kind is None:
        if project:
            resolved_scope_kind: AssetScopeKindValue = "project"
        elif session:
            resolved_scope_kind = "session"
        elif owner_ai:
            resolved_scope_kind = "ai"
        elif owner_user:
            resolved_scope_kind = "user"
        else:
            resolved_scope_kind = "legacy_unscoped"
    else:
        resolved_scope_kind = _normalize_asset_scope_kind(scope_kind, default="user")

    return {
        "schema_version": 2,
        "owner_user_id": owner_user,
        "owner_ai_instance_id": owner_ai,
        "created_by_ai_instance_id": created_by_ai,
        "session_id": session,
        "project_id": project,
        "source_execution_id": execution,
        "asset_role": role,
        "visibility": resolved_visibility,
        "scope_kind": resolved_scope_kind,
    }


def apply_asset_scope_metadata(metadata: Mapping[str, object], **scope_kwargs: object) -> dict[str, object]:
    updated = dict(metadata)
    scope = build_asset_scope_metadata(**scope_kwargs)
    for key, value in scope.items():
        if value is not None or key in {"schema_version", "asset_role", "visibility", "scope_kind"}:
            updated[key] = value
    return updated


def get_asset_role(meta: Mapping[str, object]) -> str:
    raw = str(meta.get("asset_role") or "").strip()
    if raw:
        return raw
    if is_profile_asset(meta, include_legacy_hints=True, require_explicit_role=False):
        return AssetRole.PROFILE_IMAGE.value
    return AssetRole.GALLERY_ITEM.value


def is_gallery_hidden_internal_asset(
    meta: Mapping[str, object],
    *,
    include_legacy_hints: bool = True,
) -> bool:
    role = str(meta.get("asset_role") or "").strip()
    if role in _GALLERY_HIDDEN_INTERNAL_ROLES:
        return True
    return is_profile_asset(
        meta,
        include_legacy_hints=include_legacy_hints,
        require_explicit_role=False,
    )


def is_profile_asset(
    meta: Mapping[str, object],
    *,
    include_legacy_hints: bool = True,
    require_explicit_role: bool = False,
) -> bool:
    if str(meta.get("asset_role") or "").strip() == AssetRole.PROFILE_IMAGE.value:
        return True
    if require_explicit_role or not include_legacy_hints:
        return False

    tags = meta.get("tags", []) or []
    tag_set = {str(tag).strip().lower() for tag in tags if str(tag).strip()} if isinstance(tags, list) else set()
    if tag_set & _LEGACY_PROFILE_TAGS:
        return True

    title_normalized = str(meta.get("title") or "").strip().lower()
    desc_normalized = str(meta.get("description") or "").strip().lower()
    if title_normalized == "profile_image" and desc_normalized == "user profile image":
        return True
    return desc_normalized in _LEGACY_PROFILE_DESCRIPTIONS


def is_asset_visible_to_scope(
    meta: Mapping[str, object],
    *,
    owner_user_id: object | None = None,
    owner_ai_instance_id: object | None = None,
    include_legacy_unscoped: bool = False,
    include_profile_assets: bool = False,
) -> bool:
    if not include_profile_assets and is_gallery_hidden_internal_asset(meta):
        return False

    requested_user = normalize_scope_id(owner_user_id)
    requested_ai = normalize_scope_id(owner_ai_instance_id)

    asset_user = normalize_scope_id(meta.get("owner_user_id"))
    asset_ai = normalize_scope_id(meta.get("owner_ai_instance_id"))
    created_by_ai = normalize_scope_id(meta.get("created_by_ai_instance_id"))

    if requested_user is not None:
        if asset_user is None:
            if not include_legacy_unscoped:
                return False
        elif asset_user != requested_user:
            return False

    if requested_ai is not None:
        ai_candidates = {value for value in (asset_ai, created_by_ai) if value}
        if not ai_candidates:
            # User-root/common gallery assets (for example manual gallery uploads or
            # pre-AI-scope generated images) are still visible in the current-AI
            # view when their user owner already matched above. Legacy unscoped
            # assets remain gated by include_legacy_unscoped before this point.
            return asset_user is not None and (requested_user is None or asset_user == requested_user)
        if requested_ai not in ai_candidates:
            return False

    return True
