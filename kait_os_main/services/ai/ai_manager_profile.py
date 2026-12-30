"""Transaction-neutral profile update service for the canonical AI Manager.

The caller must resolve an owner-scoped ``AIInstance`` before using this module.
This service validates explicit profile changes, applies deterministic text patches,
materializes supported image-search assets, and stages the canonical CRUD update.
It deliberately does not commit, emit events, enqueue indexing, or select a target.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from pydantic import ValidationError

from kait_os_main.contracts.ai_profile_limits import (
    AI_PROFILE_DESCRIPTION_MAX_LENGTH,
    AI_PROFILE_NAME_MAX_LENGTH,
    AI_PROFILE_PURPOSE_MAX_LENGTH,
    AI_PROFILE_TEXT_LIMITS,
)
from kait_os_main.contracts.intelligence_taxonomy import normalize_category_path
from kait_os_main.core.config import Config as CoreConfig
from kait_os_main.crud.ai import crud_cognitive_architecture
from kait_os_main.modules.image_manager.services.storage import StorageService
from kait_os_main.schemas.cognitive_architecture import AIInstanceUpdate, AiMotionAvatar
from kait_os_main.schemas.profile_image import (
    sanitize_profile_image_url_output,
    validate_profile_image_url_input,
)

_PROFILE_IMAGE_ASSET_ID_PATTERN = re.compile(r"(?:^|/)api/v1/image-search/assets/([0-9a-fA-F-]+)$")
_ALLOWED_PROFILE_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp"}
_PROFILE_IMAGE_NOOP_KEYS = {"reason", "note", "message", "explanation", "unchanged", "no_change", "keep", "skip"}
_PROFILE_FIELDS = {"name", "description", "purpose", "category", "profile_image_url", "motion_avatar"}
_PATCHABLE_TEXT_FIELDS = {"name", "description", "purpose"}
_PATCH_OPS = {"replace", "append", "prepend", "remove", "insert_before", "insert_after"}


class AIManagerProfileError(ValueError):
    """Explicit profile changes are invalid or cannot be materialized."""

    def __init__(self, message: str, *, code: str = "invalid_profile_update"):
        self.code = code
        super().__init__(message)


@dataclass(slots=True)
class AIManagerProfileMaterializationTracker:
    """Track profile image files created before the surrounding DB commit."""

    created_paths: list[Path] = field(default_factory=list)

    def record(self, path: Path) -> None:
        resolved = Path(path)
        if resolved not in self.created_paths:
            self.created_paths.append(resolved)

    async def compensate(self) -> list[str]:
        warnings: list[str] = []
        for path in reversed(self.created_paths):
            try:
                await asyncio.to_thread(path.unlink, missing_ok=True)
            except Exception as exc:
                warnings.append(
                    f"profile_image_compensation_failed:{path.name}:{type(exc).__name__}"
                )
        self.created_paths.clear()
        return warnings

    def clear(self) -> None:
        self.created_paths.clear()


@dataclass(frozen=True)
class AIManagerProfileUpdateResult:
    changed: bool
    changed_fields: tuple[str, ...]
    profile: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "changed": self.changed,
            "changed_fields": list(self.changed_fields),
            "profile": dict(self.profile),
        }


def safe_profile_payload(ai_instance: Any) -> dict[str, Any]:
    """Return the public profile allowlist without embedded image bodies."""

    image = sanitize_profile_image_url_output(getattr(ai_instance, "profile_image_url", None))
    payload: dict[str, Any] = {
        "ai_instance_id": str(getattr(ai_instance, "ai_instance_id", "")),
        "name": getattr(ai_instance, "name", "") or "",
        "description": getattr(ai_instance, "description", None),
        "purpose": getattr(ai_instance, "purpose", None),
        "category": getattr(ai_instance, "category", "_uncategorized"),
    }
    tags = [str(item).strip() for item in (getattr(ai_instance, "tags", None) or []) if str(item).strip()]
    if tags:
        payload["tags"] = tags
    if image and image.startswith("data:"):
        payload["profile_image_embedded"] = True
    elif image:
        payload["profile_image_url"] = image
    # Motion is part of the AI's own identity surface: an AI must be able to read
    # back the slots it authored, not only write them.
    motion_avatar = getattr(ai_instance, "motion_avatar", None)
    if isinstance(motion_avatar, Mapping):
        payload["motion_avatar"] = dict(motion_avatar)
    return {key: value for key, value in payload.items() if value is not None}


def _text_patch_error(message: str, code: str) -> AIManagerProfileError:
    return AIManagerProfileError(message, code=code)


def _validate_patch_target(
    *, current_text: str, target_text: str, index: int, target_name: str, replace_all: bool
) -> None:
    if not target_text:
        raise _text_patch_error(
            f"patches[{index}] {target_name} must not be empty.",
            "invalid_patch_target",
        )
    match_count = current_text.count(target_text)
    if match_count == 0:
        raise _text_patch_error(
            f"patches[{index}] {target_name} was not found in the current field.",
            "patch_target_not_found",
        )
    if match_count > 1 and not replace_all:
        raise _text_patch_error(
            f"patches[{index}] {target_name} matched {match_count} times; use replace_all=true or a unique target.",
            "ambiguous_patch_target",
        )


def apply_profile_patches(*, ai_instance: Any, patches: list[Any]) -> dict[str, str | None]:
    """Apply exact text patches to a previously owner-resolved AI profile."""

    if not patches:
        raise _text_patch_error("patches must be a non-empty list.", "invalid_patches")
    patched_values: dict[str, str | None] = {}

    for index, patch in enumerate(patches):
        if not isinstance(patch, Mapping):
            raise _text_patch_error(f"patches[{index}] must be an object.", "invalid_patch")

        if "field" in patch and "target" in patch:
            if str(patch.get("field") or "").strip() != str(patch.get("target") or "").strip():
                raise _text_patch_error(
                    f"patches[{index}] field and target disagree.",
                    "conflicting_patch_aliases",
                )
        field = str(patch.get("field") or patch.get("target") or "").strip()
        if field not in _PATCHABLE_TEXT_FIELDS:
            raise _text_patch_error(
                "patch field/target must be name, description, or purpose.",
                "invalid_patch_field",
            )

        op = str(patch.get("op") or "replace").strip().lower()
        if op not in _PATCH_OPS:
            raise _text_patch_error(f"Unsupported patch op: {op}", "invalid_patch_op")

        aliases = [key for key in ("content", "newText", "value") if key in patch]
        if len(aliases) > 1:
            alias_values = {"" if patch.get(key) is None else str(patch.get(key)) for key in aliases}
            if len(alias_values) > 1:
                raise _text_patch_error(
                    f"patches[{index}] content aliases disagree.",
                    "conflicting_patch_aliases",
                )
        content_present = bool(aliases)
        content_text = "" if not content_present or patch.get(aliases[0]) is None else str(patch.get(aliases[0]))
        if op in {"replace", "append", "prepend", "insert_before", "insert_after"} and not content_present:
            raise _text_patch_error(
                f"patches[{index}] {op} requires content.",
                "missing_patch_content",
            )

        current = patched_values.get(field, getattr(ai_instance, field, None))
        current_text = "" if current is None else str(current)
        replace_all = bool(patch.get("replace_all"))

        if op == "replace":
            if "oldText" in patch:
                old_text = "" if patch.get("oldText") is None else str(patch.get("oldText"))
                _validate_patch_target(
                    current_text=current_text,
                    target_text=old_text,
                    index=index,
                    target_name="oldText",
                    replace_all=replace_all,
                )
                current_text = current_text.replace(old_text, content_text, -1 if replace_all else 1)
            else:
                current_text = content_text
        elif op == "append":
            current_text += content_text
        elif op == "prepend":
            current_text = content_text + current_text
        elif op == "remove":
            if "oldText" not in patch:
                raise _text_patch_error(
                    f"patches[{index}] remove requires oldText.",
                    "missing_patch_target",
                )
            old_text = "" if patch.get("oldText") is None else str(patch.get("oldText"))
            _validate_patch_target(
                current_text=current_text,
                target_text=old_text,
                index=index,
                target_name="oldText",
                replace_all=replace_all,
            )
            current_text = current_text.replace(old_text, "", -1 if replace_all else 1)
        else:
            if "anchor" in patch and "oldText" in patch and str(patch.get("anchor") or "") != str(patch.get("oldText") or ""):
                raise _text_patch_error(
                    f"patches[{index}] anchor and oldText disagree.",
                    "conflicting_patch_aliases",
                )
            anchor = patch.get("anchor", patch.get("oldText"))
            if anchor is None:
                raise _text_patch_error(
                    f"patches[{index}] {op} requires anchor or oldText.",
                    "missing_patch_anchor",
                )
            anchor_text = str(anchor)
            _validate_patch_target(
                current_text=current_text,
                target_text=anchor_text,
                index=index,
                target_name="anchor",
                replace_all=replace_all,
            )
            insertion = f"{content_text}{anchor_text}" if op == "insert_before" else f"{anchor_text}{content_text}"
            current_text = current_text.replace(anchor_text, insertion, -1 if replace_all else 1)

        if field == "name":
            normalized = current_text.strip()
            if not normalized:
                raise _text_patch_error("name must not be empty.", "invalid_name")
            if len(normalized) > AI_PROFILE_NAME_MAX_LENGTH:
                raise _text_patch_error(
                    f"name must not exceed {AI_PROFILE_NAME_MAX_LENGTH} characters.",
                    "name_too_long",
                )
            patched_values[field] = normalized
        elif field == "description":
            normalized = current_text.strip()
            if len(normalized) > AI_PROFILE_DESCRIPTION_MAX_LENGTH:
                raise _text_patch_error(
                    f"description must not exceed {AI_PROFILE_DESCRIPTION_MAX_LENGTH} characters.",
                    "description_too_long",
                )
            patched_values[field] = normalized or None
        else:
            normalized = current_text.strip()
            if len(normalized) > AI_PROFILE_PURPOSE_MAX_LENGTH:
                raise _text_patch_error(
                    f"purpose must not exceed {AI_PROFILE_PURPOSE_MAX_LENGTH} characters.",
                    "purpose_too_long",
                )
            patched_values[field] = normalized or None

    return patched_values


def _is_profile_image_url_candidate(value: str) -> bool:
    normalized = value.strip()
    return bool(
        normalized
        and normalized.startswith(("data:image/", "http://", "https://", "/"))
    )


def _extract_profile_image_url_from_object(value: Mapping[str, Any]) -> tuple[bool, str | None, bool]:
    raw_url: Any
    image_url = value.get("image_url")
    if isinstance(image_url, Mapping) and "url" in image_url:
        raw_url = image_url.get("url")
    elif "url" in value:
        raw_url = value.get("url")
    else:
        lowered_keys = {str(key).strip().lower() for key in value}
        if lowered_keys and lowered_keys.issubset(_PROFILE_IMAGE_NOOP_KEYS):
            return True, None, False
        return False, None, False

    if raw_url is None:
        return True, None, True
    if not isinstance(raw_url, str):
        return False, None, False
    normalized = raw_url.strip()
    if not normalized:
        return True, None, True
    if not _is_profile_image_url_candidate(normalized):
        return False, None, False
    try:
        return True, validate_profile_image_url_input(normalized), True
    except ValueError:
        return False, None, False


def normalize_profile_image_url_input(value: Any) -> tuple[bool, str | None, bool]:
    """Normalize direct and image_url-shaped inputs.

    Returns ``(valid, normalized_url, should_apply)``. A no-op explanatory
    object is valid with ``should_apply=False``.
    """

    if value is None:
        return True, None, True
    if isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            return True, None, True
        if normalized.startswith(("{", "[")):
            try:
                return normalize_profile_image_url_input(json.loads(normalized))
            except json.JSONDecodeError:
                return False, None, False
        if not _is_profile_image_url_candidate(normalized):
            return False, None, False
        try:
            return True, validate_profile_image_url_input(normalized), True
        except ValueError:
            return False, None, False
    if isinstance(value, Mapping):
        return _extract_profile_image_url_from_object(value)
    if isinstance(value, list):
        saw_noop = False
        saw_clear = False
        saw_valid = False
        for item in value:
            valid, normalized, should_apply = normalize_profile_image_url_input(item)
            if not valid:
                continue
            saw_valid = True
            if not should_apply:
                saw_noop = True
            elif normalized is None:
                saw_clear = True
            else:
                return True, normalized, True
        if saw_clear:
            return True, None, True
        if saw_noop:
            return True, None, False
        if saw_valid:
            return True, None, True
        return False, None, False
    return False, None, False


def _profile_image_extension(asset_meta: Mapping[str, Any]) -> str:
    for key in ("original_filename", "storage_key", "original_url"):
        candidate = asset_meta.get(key)
        if isinstance(candidate, str):
            suffix = Path(candidate.split("?", 1)[0]).suffix.lower()
            if suffix in _ALLOWED_PROFILE_IMAGE_EXTENSIONS:
                return suffix
    return ".png"


def profile_image_asset_id(profile_image_url: str | None) -> str | None:
    """Return an image-search asset UUID embedded in a supported local URL."""

    if not isinstance(profile_image_url, str):
        return None
    match = _PROFILE_IMAGE_ASSET_ID_PATTERN.search(profile_image_url.split("?", 1)[0].rstrip("/"))
    return match.group(1) if match is not None else None


async def materialize_profile_image_url(
    profile_image_url: str,
    *,
    storage: StorageService | None = None,
    tracker: AIManagerProfileMaterializationTracker | None = None,
) -> str:
    """Copy an image-search asset to durable profile storage when required."""

    normalized = profile_image_url.strip()
    image_id = profile_image_asset_id(normalized)
    if image_id is None:
        return normalized
    storage = storage or StorageService()
    metadata = await storage.load_metadata()
    asset_meta = metadata.get(image_id)
    if not isinstance(asset_meta, Mapping):
        raise AIManagerProfileError(
            "The selected image-search asset was not found.",
            code="profile_image_asset_not_found",
        )
    image_bytes = await storage.read_asset_bytes(image_id)
    filename = f"{uuid4()}{_profile_image_extension(asset_meta)}"
    target_dir = CoreConfig.ASSETS_DIR / "profiles"
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / filename
    await asyncio.to_thread(target_path.write_bytes, image_bytes)
    if tracker is not None:
        tracker.record(target_path)
    return f"/api/v1/assets/images/profiles/{filename}"


async def build_profile_update_fields(
    *,
    ai_instance: Any,
    changes: Mapping[str, Any],
    storage: StorageService | None = None,
    materialize_images: bool = True,
    materialization_tracker: AIManagerProfileMaterializationTracker | None = None,
) -> dict[str, Any]:
    """Validate explicit changes and return canonical changed fields only."""

    if not isinstance(changes, Mapping):
        raise AIManagerProfileError("profile changes must be an object.")
    unexpected = sorted(set(changes) - (_PROFILE_FIELDS | {"patches"}))
    if unexpected:
        raise AIManagerProfileError(
            "Unexpected profile fields: " + ", ".join(unexpected),
            code="unexpected_profile_fields",
        )
    if not any(field in changes for field in (_PROFILE_FIELDS | {"patches"})):
        raise AIManagerProfileError(
            "At least one profile field or patch is required.",
            code="missing_update_fields",
        )

    update_fields: dict[str, Any] = {}
    if "patches" in changes:
        patches = changes.get("patches")
        if not isinstance(patches, list):
            raise AIManagerProfileError("patches must be a non-empty list.", code="invalid_patches")
        direct_text = sorted(_PATCHABLE_TEXT_FIELDS.intersection(changes))
        if direct_text:
            raise AIManagerProfileError(
                "patches and direct name/description/purpose fields cannot be combined.",
                code="patch_field_conflict",
            )
        update_fields.update(apply_profile_patches(ai_instance=ai_instance, patches=patches))

    if "name" in changes:
        if changes.get("name") is None:
            raise AIManagerProfileError("name must not be null.", code="invalid_name")
        name = str(changes.get("name")).strip()
        if not name:
            raise AIManagerProfileError("name must not be empty.", code="invalid_name")
        if len(name) > AI_PROFILE_NAME_MAX_LENGTH:
            raise AIManagerProfileError(
                f"name must not exceed {AI_PROFILE_NAME_MAX_LENGTH} characters.",
                code="name_too_long",
            )
        update_fields["name"] = name

    for profile_field in ("description", "purpose"):
        if profile_field in changes:
            limit = AI_PROFILE_TEXT_LIMITS[profile_field]
            raw = changes.get(profile_field)
            normalized = None if raw is None else str(raw).strip() or None
            if normalized is not None and len(normalized) > limit:
                raise AIManagerProfileError(
                    f"{profile_field} must not exceed {limit} characters.",
                    code=f"{profile_field}_too_long",
                )
            update_fields[profile_field] = normalized

    if "category" in changes:
        raw_category = changes.get("category")
        if raw_category is None:
            raise AIManagerProfileError("category must not be null.", code="invalid_category")
        try:
            update_fields["category"] = normalize_category_path(str(raw_category).strip())
        except ValueError as exc:
            raise AIManagerProfileError(str(exc), code="invalid_category") from exc

    if "profile_image_url" in changes:
        valid, normalized_url, should_apply = normalize_profile_image_url_input(changes.get("profile_image_url"))
        if not valid:
            raise AIManagerProfileError(
                "profile_image_url must be a URL string, null, or image_url object.",
                code="invalid_profile_image_url",
            )
        if should_apply:
            if normalized_url is not None and materialize_images:
                normalized_url = await materialize_profile_image_url(
                    normalized_url,
                    storage=storage,
                    tracker=materialization_tracker,
                )
            update_fields["profile_image_url"] = normalized_url

    if "motion_avatar" in changes:
        # Motion slots are validated by the canonical schema, so the tool surface
        # cannot drift from what the renderer accepts. An AI authoring its own
        # motion gets the same contract the Owner's Studio editor enforces.
        raw_motion = changes.get("motion_avatar")
        if raw_motion is None:
            update_fields["motion_avatar"] = None
        else:
            if not isinstance(raw_motion, Mapping):
                raise AIManagerProfileError(
                    "motion_avatar must be an object or null.",
                    code="invalid_motion_avatar",
                )
            try:
                validated_motion = AiMotionAvatar(**dict(raw_motion))
            except ValidationError as exc:
                errors = exc.errors()
                first = errors[0] if errors else {}
                location = ".".join(str(part) for part in first.get("loc", ()))
                detail = first.get("msg", "invalid payload")
                raise AIManagerProfileError(
                    f"motion_avatar is invalid at {location or 'payload'}: {detail}",
                    code="invalid_motion_avatar",
                ) from exc
            update_fields["motion_avatar"] = validated_motion.model_dump(mode="json", exclude_none=True)

    return {
        field: value
        for field, value in update_fields.items()
        if getattr(ai_instance, field, None) != value
    }


async def stage_profile_update(
    *,
    db: Any,
    ai_instance: Any,
    changes: Mapping[str, Any],
    storage: StorageService | None = None,
    materialization_tracker: AIManagerProfileMaterializationTracker | None = None,
) -> AIManagerProfileUpdateResult:
    """Stage a canonical AIInstance update without committing or side effects."""

    update_fields = await build_profile_update_fields(
        ai_instance=ai_instance,
        changes=changes,
        storage=storage,
        materialize_images=True,
        materialization_tracker=materialization_tracker,
    )
    if not update_fields:
        return AIManagerProfileUpdateResult(
            changed=False,
            changed_fields=(),
            profile=safe_profile_payload(ai_instance),
        )

    updated = await crud_cognitive_architecture.update_ai_instance(
        db=db,
        ai_instance_id=ai_instance.ai_instance_id,
        ai_data=AIInstanceUpdate(**update_fields),
    )
    if updated is None:
        raise AIManagerProfileError("AI profile update failed.", code="profile_update_failed")
    return AIManagerProfileUpdateResult(
        changed=True,
        changed_fields=tuple(sorted(update_fields)),
        profile=safe_profile_payload(updated),
    )


__all__ = [
    "AIManagerProfileError",
    "AIManagerProfileMaterializationTracker",
    "AIManagerProfileUpdateResult",
    "apply_profile_patches",
    "build_profile_update_fields",
    "materialize_profile_image_url",
    "normalize_profile_image_url_input",
    "profile_image_asset_id",
    "safe_profile_payload",
    "stage_profile_update",
]
