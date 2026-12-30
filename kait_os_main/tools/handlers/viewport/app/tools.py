import asyncio
import logging
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from .asset_persistence import persist_ui_app_asset_dependencies, persist_ui_app_style_dependencies
from .namespace import get_app_storage_namespace
from .registry import (
    VALID_ARTIFACT_TYPES,
    ViewportRegistryLockError,
    _delete_artifact_internal,
    _find_artifact_by_viewport_id,
    _get_artifact,
    _get_artifact_version,
    _get_version_count,
    _list_artifacts_internal,
    _list_versions,
    _normalize_identifier,
    _register_artifact,
)
from .utils import _apply_patch, _calculate_diff_info, _fuzzy_find_best_match
from .validator import ArtifactValidator

logger = logging.getLogger(__name__)


_MANAGE_OPERATION_ALIASES = {
    "create": "create",
    "new": "create",
    "upsert": "upsert",
    "update": "update",
    "edit": "update",
    "modify": "update",
    "patch": "patch",
    "delete": "delete",
    "remove": "delete",
}

_SUPPORTED_MANAGE_OPERATIONS = ("create", "update", "patch", "delete", "upsert")
_APP_ID_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_DEFAULT_ARTIFACT_LIST_LIMIT = 20
_MAX_ARTIFACT_LIST_LIMIT = 50


async def _register_artifact_async(session_id: str, identifier: str, data: dict[str, Any]) -> dict[str, Any]:
    """Run blocking registry writes off the event loop."""
    return await asyncio.to_thread(_register_artifact, session_id, identifier, data)


async def _delete_artifact_internal_async(session_id: str, identifier: str) -> bool:
    """Run blocking registry deletes off the event loop."""
    return await asyncio.to_thread(_delete_artifact_internal, session_id, identifier)


def _read_app_version_snapshot(
    storage_namespace: str,
    app_id: str,
    version: int,
) -> tuple[str, dict[str, Any] | None, int, dict[str, Any] | None, dict[str, Any] | None, list[str]]:
    """Read one immutable version and its comparison snapshot in one worker thread."""
    identifier, _ = _resolve_lookup_identifier(storage_namespace, app_id)
    current = _get_artifact(storage_namespace, identifier)
    available_apps = []
    if not current:
        available_apps = [a["identifier"] for a in _list_artifacts_internal(storage_namespace)]
        return identifier, None, 0, None, None, available_apps
    total_versions = _get_version_count(storage_namespace, identifier)
    version_data = _get_artifact_version(storage_namespace, identifier, version)
    previous_data = _get_artifact_version(storage_namespace, identifier, version - 1) if version > 1 else None
    return identifier, current, total_versions, version_data, previous_data, available_apps


def _read_app_versions_snapshot(
    storage_namespace: str,
    app_id: str,
) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
    """Read current identity and immutable version summaries in one worker thread."""
    identifier, _ = _resolve_lookup_identifier(storage_namespace, app_id)
    current = _get_artifact(storage_namespace, identifier)
    versions = _list_versions(storage_namespace, identifier) if current else []
    return identifier, current, versions


def _read_restore_snapshot(
    storage_namespace: str,
    app_id: str,
    version: int,
) -> tuple[str, dict[str, Any] | None, int, dict[str, Any] | None]:
    """Read the source snapshot for a restore without blocking the event loop."""
    identifier, _ = _resolve_lookup_identifier(storage_namespace, app_id)
    current = _get_artifact(storage_namespace, identifier)
    if not current:
        return identifier, None, 0, None
    total_versions = _get_version_count(storage_namespace, identifier)
    old_version_data = _get_artifact_version(storage_namespace, identifier, version)
    return identifier, current, total_versions, old_version_data


def _app_error(
    *,
    app_id: str | None = None,
    code: str,
    message: str,
    hint: str | None = None,
    retriable: bool = False,
    status: str = "error",
    **extra: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "success": False,
        "status": status,
        "error_code": code,
        "error_message": message,
        "retriable": retriable,
    }
    if app_id is not None:
        payload["app_id"] = app_id
    _ = hint
    extra.pop("storage_namespace", None)
    extra.pop("available_apps", None)
    extra.pop("available_app_ids", None)
    payload.update(extra)
    return payload


def _asset_persistence_error(identifier: str, code_issues: list, style_issues: list) -> dict[str, Any]:
    issues = [
        {"field": field, **issue}
        for field, group in (("code", code_issues), ("styles", style_issues))
        for issue in group[:8]
    ][:8]
    error = _app_error(
        app_id=identifier, code="APP_ASSET_NOT_DURABLE",
        message="App version not saved: one or more managed assets could not be stored.",
        unresolved_asset_count=len(code_issues) + len(style_issues), unresolved_assets=issues,
    )
    error["hint"] = ("Check the listed references. For a missing asset or unusable delivery link, copy the exact "
                     "canonical asset URL from the generating tool result; do not guess the ID. Change only the "
                     "affected references and submit again with the same app_id.")
    return error


def _validate_app_id(app_id: str | None) -> tuple[str | None, dict[str, Any] | None]:
    if not isinstance(app_id, str):
        return None, _app_error(
            code="INVALID_APP_ID",
            message="app_id must be a non-empty kebab-case string.",
            hint="Use format like 'counter-app'.",
        )

    raw = app_id.strip()
    if not raw:
        return None, _app_error(
            code="INVALID_APP_ID",
            message="app_id must be a non-empty kebab-case string.",
            hint="Use format like 'counter-app'.",
        )

    normalized = _normalize_identifier(raw)
    if normalized != raw or _APP_ID_PATTERN.fullmatch(raw) is None:
        return None, _app_error(
            code="INVALID_APP_ID",
            message=f"Invalid app_id '{raw}'.",
            hint="Use lowercase kebab-case (e.g., 'counter-app').",
        )

    return normalized, None


def _validate_version(version: Any) -> tuple[int | None, dict[str, Any] | None]:
    if isinstance(version, bool):
        return None, _app_error(
            code="INVALID_VERSION",
            message="version must be an integer >= 1.",
            hint="Use a positive integer like 1, 2, 3.",
        )
    try:
        parsed = int(version)
    except (TypeError, ValueError):
        return None, _app_error(
            code="INVALID_VERSION",
            message="version must be an integer >= 1.",
            hint="Use a positive integer like 1, 2, 3.",
        )

    if parsed < 1:
        return None, _app_error(
            code="INVALID_VERSION",
            message="version must be >= 1.",
            hint="Use a positive integer like 1, 2, 3.",
        )

    return parsed, None


def _normalize_optional_param(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    return value if value.strip() else None


def _coerce_bool_param(value: Any, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off", ""}:
            return False
    return default


def _normalize_manage_operation(operation: str | None) -> str | None:
    raw = (operation or "create").strip().lower()
    return _MANAGE_OPERATION_ALIASES.get(raw)


def _resolve_list_limit(limit: Any) -> tuple[int | None, dict[str, Any] | None]:
    if limit is None:
        return _DEFAULT_ARTIFACT_LIST_LIMIT, None
    try:
        parsed = int(limit)
    except (TypeError, ValueError):
        return None, _app_error(
            code="INVALID_LIMIT",
            message=f"limit must be an integer between 1 and {_MAX_ARTIFACT_LIST_LIMIT}.",
        )
    if parsed < 1 or parsed > _MAX_ARTIFACT_LIST_LIMIT:
        return None, _app_error(
            code="INVALID_LIMIT",
            message=f"limit must be between 1 and {_MAX_ARTIFACT_LIST_LIMIT}.",
        )
    return parsed, None


def _resolve_page_offset(page_token: Any) -> tuple[int | None, dict[str, Any] | None]:
    if page_token in (None, ""):
        return 0, None
    try:
        offset = int(page_token)
    except (TypeError, ValueError):
        return None, _app_error(
            code="INVALID_PAGE_TOKEN",
            message="page_token must be a non-negative integer offset string.",
        )
    if offset < 0:
        return None, _app_error(
            code="INVALID_PAGE_TOKEN",
            message="page_token must be a non-negative integer offset string.",
        )
    return offset, None


def _resolve_filter_type(filter_type: Any) -> tuple[str | None, dict[str, Any] | None]:
    if filter_type is None:
        return None, None
    if not isinstance(filter_type, str) or not filter_type.strip():
        return None, _app_error(
            code="INVALID_FILTER_TYPE",
            message=f"filter_type must be one of: {', '.join(sorted(VALID_ARTIFACT_TYPES))}.",
        )
    normalized = filter_type.strip().lower()
    if normalized not in VALID_ARTIFACT_TYPES:
        return None, _app_error(
            code="INVALID_FILTER_TYPE",
            message=f"filter_type must be one of: {', '.join(sorted(VALID_ARTIFACT_TYPES))}.",
        )
    return normalized, None


def _resolve_lookup_identifier(session_id: str, app_id: str) -> tuple[str, bool]:
    requested = _normalize_identifier(app_id)
    best_match, corrected = _fuzzy_find_best_match(session_id, requested)
    if best_match:
        return _normalize_identifier(best_match), corrected
    return requested, False


def _not_found_with_namespace_diagnostics(
    *,
    app_id: str,
    storage_namespace: str,
    available_apps: list[str] | None = None,
    action_hint: str = "Use list_artifacts to see available app IDs.",
) -> dict[str, Any]:
    # Do not scan or disclose other account namespaces from a not-found path.
    _ = storage_namespace
    _ = action_hint
    _ = available_apps
    return _app_error(
        app_id=app_id,
        code="APP_NOT_FOUND",
        message=f"App '{app_id}' not found.",
        retriable=False,
    )


def _lock_error_payload(*, app_id: str | None, storage_namespace: str, exc: ViewportRegistryLockError) -> dict[str, Any]:
    retry_after_ms = int(getattr(exc, "retry_after_ms", 100))
    _ = storage_namespace
    return _app_error(
        app_id=app_id,
        code="RESOURCE_LOCKED",
        message="App registry is currently locked by another writer.",
        retriable=True,
        http_status=423,
        retry_after_ms=retry_after_ms,
    )


async def create_artifact(
    content: str | None = None,
    identifier: str | None = None,
    artifact_type: str = "html",
    title: str | None = None,
    styles: str | None = None,
    language: str = "javascript",
    skip_validation: bool = False,
    asset_dependencies: list[str] | None = None,
    *,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """
    Create or update an artifact. If identifier already exists, updates it instead.

    IMPORTANT RULES FOR AI:
    - Assign a descriptive kebab-case identifier (e.g., 'counter-app', 'data-chart')
    - REUSE the same identifier when modifying → this updates instead of creating new
    - DO NOT create multiple artifacts with different identifiers for the same thing
    - Check list_artifacts first if unsure what exists

    Args:
        content: Source code (HTML/JSX/SVG/Mermaid/code)
        identifier: Unique kebab-case identifier for this artifact.
                   If same identifier exists, UPDATE instead of create.
                   If omitted, auto-generates from title.
        artifact_type: Type (html, react, svg, mermaid, code)
        title: Display title
        styles: Additional CSS (for html/react)
        language: Language for syntax highlighting (for code type)
        skip_validation: Skip syntax validation
        _context: Execution context

    Returns:
        Artifact data with viewport_id, is_update flag

    Validation Behavior:
        If validation fails and skip_validation=False:
        - Returns error with fix suggestions
        - AI should fix and call with SAME identifier (not create new)
        - Or set skip_validation=True for fallback render
    """
    if artifact_type not in VALID_ARTIFACT_TYPES:
        return {
            "success": False,
            "error": f"Invalid artifact_type: {artifact_type}. Valid types: {list(VALID_ARTIFACT_TYPES)}",
        }

    if not content and identifier:
        # Check later if existing, otherwise this is invalid
        pass
    elif not content:
        return {"success": False, "error": "Content is required for new artifact"}

    # Normalize identifier
    session_id = get_app_storage_namespace(_context)
    if identifier:
        identifier = _normalize_identifier(identifier)
    else:
        identifier = _normalize_identifier(title or "Artifact")

    # Check if artifact already exists → this is an UPDATE
    existing = _get_artifact(session_id, identifier)
    is_update = existing is not None

    if not content and not is_update:
        return {"success": False, "error": f"Content is required to create new artifact '{identifier}'"}

    # Determine final content
    final_content = content if content is not None else existing["content"]

    # ==================== Syntax Validation ====================
    validation_warnings = []
    # Only validate if content is changing or it's a new artifact
    if content and not skip_validation and artifact_type in ("react", "html", "code"):
        is_valid, errors = await asyncio.to_thread(ArtifactValidator.validate_js, final_content, artifact_type)

        if not is_valid:
            error_count = sum(1 for e in errors if e.get("severity") == "error")

            if error_count > 0:
                unavailable = any(e.get("code") == "APP_VALIDATION_UNAVAILABLE" for e in errors)
                logger.warning(f"Artifact validation failed: {error_count} errors found")

                return {
                    "success": False,
                    "error_code": "APP_VALIDATION_UNAVAILABLE" if unavailable else "APP_VALIDATION_FAILED",
                    "error": (
                        "Inline JavaScript syntax checker unavailable; retry after checking compiler availability."
                        if unavailable else f"Syntax validation failed with {error_count} error(s)"
                    ),
                    **ArtifactValidator.public_diagnostics(errors),
                    "identifier": identifier,  # ← CRITICAL: AI must reuse this
                    "hint": (
                        f"Fix the errors and call create_artifact with identifier='{identifier}' "
                        f"(SAME identifier to update, NOT a new one). "
                        f"Or set skip_validation=True for fallback code display."
                    ),
                }

            # Warnings only - proceed
            validation_warnings = [e for e in errors if e.get("severity") == "warning"]
            if validation_warnings:
                logger.info(f"Artifact has {len(validation_warnings)} warning(s), proceeding")

    # Merge metadata before asset promotion so the separate CSS field participates
    # in the same durable dependency contract as the source document.
    final_title = title if title is not None else (existing.get("title", "Artifact") if existing else "Artifact")
    final_styles = styles if styles is not None else (existing.get("styles", "") if existing else "")

    if asset_dependencies is None:
        final_content, content_dependencies, unresolved_content = await persist_ui_app_asset_dependencies(
            final_content,
            artifact_type=artifact_type,
            context=_context,
        )
        final_styles, style_dependencies, unresolved_styles = await persist_ui_app_style_dependencies(
            final_styles,
            context=_context,
        )
        if unresolved_content or unresolved_styles:
            return _asset_persistence_error(identifier, unresolved_content, unresolved_styles)
        asset_dependencies = sorted({*content_dependencies, *style_dependencies})

    # Generate or reuse viewport_id
    if existing:
        viewport_id = existing["viewport_id"]
        logger.info(f"Updating artifact: {identifier} (viewport_id={viewport_id})")
    else:
        viewport_id = f"artifact_{uuid.uuid4().hex[:12]}"
        logger.info(f"Creating artifact: {identifier} (viewport_id={viewport_id})")

    # Register artifact
    artifact_data = {
        "identifier": identifier,
        "viewport_id": viewport_id,
        "artifact_type": artifact_type,
        "title": final_title,
        "content": final_content,
        "styles": final_styles,
        "language": language,
        "asset_dependencies": list(asset_dependencies or []),
        "created_at": existing["created_at"] if existing else datetime.now(UTC).isoformat(),
        "updated_at": datetime.now(UTC).isoformat(),
        "version": (existing.get("version", 0) + 1) if existing else 1,
    }
    try:
        artifact_data = await _register_artifact_async(session_id, identifier, artifact_data)
    except ViewportRegistryLockError as exc:
        return _lock_error_payload(app_id=identifier, storage_namespace=session_id, exc=exc)

    # Emit event for UI
    if _context:
        try:
            from kait_os_main.core.common.enums import SegmentType
            from kait_os_main.core.common.segment import OutputSegment

            artifact_event = {
                "type": "viewport_artifact",
                "action": "update" if is_update else "create",
                "timestamp": datetime.now(UTC).isoformat(),
                "viewport_id": viewport_id,
                "identifier": identifier,
                "data": {
                    "content": final_content,
                    "title": final_title,
                    "type": artifact_type,
                    "styles": final_styles,
                    "language": language,
                    "version": artifact_data["version"],
                },
            }

            # Add diff info if updating
            if is_update and content is not None:
                diff_info = _calculate_diff_info(existing.get("content", ""), final_content)
                artifact_event["data"]["diff_stats"] = diff_info["stats"]
            else:
                artifact_event["data"]["diff_stats"] = None

            segment = OutputSegment(
                type=SegmentType.VISUAL_BLOCK.value,
                content=artifact_event,
                stream=True,
                persist=True,
            )

            if hasattr(_context, "output_segments"):
                _context.output_segments.append(segment)
            elif hasattr(_context, "add_segment"):
                await _context.add_segment(segment)
        except Exception as e:
            logger.warning(f"Failed to emit artifact event: {e}")

    # Build artifact event for frontend (embedded in result with __visual_block__ marker)
    # NOTE: 프론트엔드가 이 content를 사용하여 뷰포트 렌더링
    # AI 컨텍스트 최적화는 히스토리 저장 시점(ChatHistoryFilter 등)에서 처리해야 함
    artifact_event = {
        "type": "viewport_artifact",
        "action": "update" if is_update else "create",
        "viewport_id": viewport_id,
        "identifier": identifier,
        "content": final_content,  # 프론트엔드 렌더링에 필요
        "title": final_title,
        "artifact_type": artifact_type,
        "styles": final_styles,
        "language": language,
        "asset_dependencies": list(asset_dependencies or []),
        "version": artifact_data["version"],
    }

    # Add diff info if updating
    if is_update and content is not None and existing:
        diff_info = _calculate_diff_info(existing.get("content", ""), final_content)
        artifact_event["diff_stats"] = diff_info["stats"]

    result = {
        "success": True,
        "identifier": identifier,
        "storage_namespace": session_id,
        "persisted_at": artifact_data.get("updated_at"),
        "viewport_id": viewport_id,
        "artifact_type": artifact_type,
        "title": final_title,
        "styles": final_styles,
        "language": language,
        "asset_dependencies": list(asset_dependencies or []),
        "is_update": is_update,
        "version": artifact_data["version"],
        "message": f"Artifact '{identifier}' {'updated' if is_update else 'created'} (v{artifact_data['version']}).",
        # CRITICAL: This marker tells the frontend to process as visual block
        "__visual_block__": artifact_event,
    }

    if validation_warnings:
        result["warnings"] = validation_warnings

    logger.info(
        f"[create_artifact] Returning with __visual_block__: viewport_id={viewport_id}, action={'update' if is_update else 'create'}"
    )
    return result


async def update_artifact(
    content: str = "",
    identifier: str | None = None,
    viewport_id: str | None = None,
    append: bool = False,
    title: str | None = None,
    styles: str | None = None,
    is_streaming: bool = False,
    skip_validation: bool = False,
    *,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """
    Update an existing artifact by identifier or viewport_id.

    PREFERRED: Use identifier (the kebab-case name you assigned).
    This is more reliable than viewport_id which is auto-generated.

    NOTE: For most updates, just call create_artifact with the same identifier.
    create_artifact auto-updates if the identifier exists.
    Use update_artifact only for streaming updates or append mode.

    Args:
        content: New content to set or append
        identifier: The kebab-case identifier (preferred)
        viewport_id: Viewport ID to update (fallback if no identifier)
        append: If True, append content to existing
        title: Update the title
        styles: Update CSS styles
        is_streaming: For streaming - True while streaming, False when done
        skip_validation: Skip syntax validation
        _context: Execution context

    Returns:
        Update result with identifier, viewport_id
    """
    if not content and not title and not styles:
        return {"success": False, "error": "At least one of content, title, or styles is required"}

    session_id = get_app_storage_namespace(_context)

    # Resolve identifier → viewport_id
    artifact_data = None
    if identifier:
        identifier = _normalize_identifier(identifier)
        artifact_data = _get_artifact(session_id, identifier)
        if artifact_data:
            viewport_id = artifact_data["viewport_id"]
        else:
            return {
                "success": False,
                "error": f"Artifact '{identifier}' not found. Use list_artifacts to see available artifacts, or create_artifact to create a new one.",
                "available_artifacts": [a["identifier"] for a in _list_artifacts_internal(session_id)],
            }
    elif viewport_id:
        resolved = _find_artifact_by_viewport_id(session_id, viewport_id)
        if resolved:
            identifier, artifact_data = resolved
        else:
            return {
                "success": False,
                "error": f"Artifact with viewport_id '{viewport_id}' not found.",
                "available_artifacts": [a["identifier"] for a in _list_artifacts_internal(session_id)],
            }
    elif not viewport_id:
        # No identifier, no viewport_id → try to find most recent artifact
        artifacts = _list_artifacts_internal(session_id)
        if artifacts:
            # Sort by updated_at and get most recent
            artifacts.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
            artifact_data = artifacts[0]
            identifier = artifact_data["identifier"]
            viewport_id = artifact_data["viewport_id"]
            logger.info(f"No identifier specified, using most recent: {identifier}")
        else:
            return {
                "success": False,
                "error": "No artifacts exist in this session. Use create_artifact first.",
            }

    # Validate if content provided
    if content and not skip_validation and not is_streaming:
        artifact_type = artifact_data.get("artifact_type", "react") if artifact_data else "react"
        if artifact_type in ("react", "html", "code"):
            is_valid, errors = await asyncio.to_thread(ArtifactValidator.validate_js, content, artifact_type)
            if not is_valid:
                error_count = sum(1 for e in errors if e.get("severity") == "error")
                if error_count > 0:
                    unavailable = any(e.get("code") == "APP_VALIDATION_UNAVAILABLE" for e in errors)
                    return {
                        "success": False,
                        "error_code": "APP_VALIDATION_UNAVAILABLE" if unavailable else "APP_VALIDATION_FAILED",
                        "error": (
                            "Inline JavaScript syntax checker unavailable; retry after checking compiler availability."
                            if unavailable else f"Syntax validation failed with {error_count} error(s)"
                        ),
                        **ArtifactValidator.public_diagnostics(errors),
                        "identifier": identifier,
                        "hint": f"Fix the errors and call again with identifier='{identifier}'.",
                    }

    if artifact_data and not is_streaming and (content or styles is not None):
        final_candidate = (
            f"{str(artifact_data.get('content', '') or '')}{content}"
            if content and append
            else (content if content else str(artifact_data.get("content", "") or ""))
        )
        final_styles = styles if styles is not None else str(artifact_data.get("styles", "") or "")
        canonical_content, content_dependencies, unresolved_content = await persist_ui_app_asset_dependencies(
            final_candidate,
            artifact_type=str(artifact_data.get("artifact_type") or "html"),
            context=_context,
        )
        canonical_styles, style_dependencies, unresolved_styles = await persist_ui_app_style_dependencies(
            final_styles,
            context=_context,
        )
        if unresolved_content or unresolved_styles:
            return _asset_persistence_error(identifier, unresolved_content, unresolved_styles)
        asset_dependencies = sorted({*content_dependencies, *style_dependencies})
    else:
        canonical_content = content
        canonical_styles = styles
        asset_dependencies = list(artifact_data.get("asset_dependencies") or []) if artifact_data else []

    # Update registry
    if artifact_data and identifier:
        updated_artifact = artifact_data.copy()
        updated_artifact["updated_at"] = datetime.now(UTC).isoformat()
        updated_artifact["version"] = updated_artifact.get("version", 0) + 1
        if content:
            updated_artifact["content"] = canonical_content
            updated_artifact["asset_dependencies"] = list(asset_dependencies or [])
        if title:
            updated_artifact["title"] = title
        if styles is not None:
            updated_artifact["styles"] = canonical_styles
        try:
            artifact_data = await _register_artifact_async(session_id, identifier, updated_artifact)
        except ViewportRegistryLockError as exc:
            return _lock_error_payload(app_id=identifier, storage_namespace=session_id, exc=exc)

    # Build update event for frontend
    update_data = {
        "isStreaming": is_streaming,
    }

    if content:
        # Save-time canonicalization may replace the submitted locator, so every
        # consumer receives the exact full source persisted by the registry.
        update_data["content"] = artifact_data.get("content", canonical_content) if artifact_data else canonical_content
        update_data["append"] = False

    if title is not None:
        update_data["title"] = title

    if styles is not None:
        update_data["styles"] = artifact_data.get("styles", canonical_styles) if artifact_data else canonical_styles

    artifact_event = {
        "type": "viewport_artifact",
        "action": "update",
        "timestamp": datetime.now(UTC).isoformat(),
        "viewport_id": viewport_id,
        "identifier": identifier,
        "data": update_data,
    }

    # Emit as output segment
    if _context:
        try:
            from kait_os_main.core.common.enums import SegmentType
            from kait_os_main.core.common.segment import OutputSegment

            segment = OutputSegment(
                type=SegmentType.VISUAL_BLOCK.value,
                content=artifact_event,
                stream=True,
                persist=False,
            )

            if hasattr(_context, "output_segments"):
                _context.output_segments.append(segment)
            elif hasattr(_context, "add_segment"):
                await _context.add_segment(segment)
        except ImportError as e:
            logger.warning(f"Could not import OutputSegment for artifact update: {e}")

    visual_block = {
        "type": "viewport_artifact",
        "action": "update",
        "viewport_id": viewport_id,
        "identifier": identifier,
        "artifact_type": artifact_data.get("artifact_type") if artifact_data else None,
        "title": artifact_data.get("title") if artifact_data else title,
        "styles": artifact_data.get("styles") if artifact_data else styles,
        "language": artifact_data.get("language") if artifact_data else None,
        "version": artifact_data.get("version") if artifact_data else None,
    }
    if artifact_data and isinstance(artifact_data.get("content"), str):
        visual_block["content"] = artifact_data["content"]

    return {
        "success": True,
        "app_id": identifier,
        "storage_namespace": session_id,
        "persisted_at": artifact_data.get("updated_at") if artifact_data else None,
        "identifier": identifier,
        "viewport_id": viewport_id,
        "content_length": len(content) if content else 0,
        "is_streaming": is_streaming,
        "version": artifact_data.get("version") if artifact_data else None,
        "message": f"Artifact '{identifier}' updated.",
        "__visual_block__": visual_block,
    }


async def list_artifacts(*, _context: dict[str, Any] | None = None, **kwargs) -> dict[str, Any]:
    """
    List all apps owned by the current account.

    Use this to:
    - Check what artifacts already exist before creating
    - Find the identifier of an artifact you want to update
    - Avoid creating duplicates

    Returns:
        List of artifacts with identifier, title, type, version
    """
    session_id = get_app_storage_namespace(_context)
    limit, limit_error = _resolve_list_limit(kwargs.get("limit"))
    if limit_error:
        return limit_error
    offset, token_error = _resolve_page_offset(kwargs.get("page_token"))
    if token_error:
        return token_error
    filter_type, filter_error = _resolve_filter_type(kwargs.get("filter_type"))
    if filter_error:
        return filter_error

    artifacts = await asyncio.to_thread(_list_artifacts_internal, session_id)

    # Sort by updated_at (most recent first)
    artifacts.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
    if filter_type is not None:
        artifacts = [item for item in artifacts if str(item.get("artifact_type", "")).lower() == filter_type]

    total_count = len(artifacts)
    if offset > total_count:
        offset = total_count
    page_end = offset + int(limit)
    artifacts_page = artifacts[offset:page_end]

    artifact_list = []
    for a in artifacts_page:
        artifact_list.append(
            {
                "app_id": a.get("identifier"),
                "title": a.get("title"),
                "type": a.get("artifact_type"),
                "version": a.get("version"),
                "persisted_at": a.get("updated_at"),
            }
        )

    payload: dict[str, Any] = {
        "count": len(artifact_list),
        "total_count": total_count,
        "artifacts": artifact_list,
    }
    if page_end < total_count:
        payload["next_page_token"] = str(page_end)
    return payload


async def manage_app(
    app_id: str,
    code: str | None = None,
    search: str | None = None,
    replace: str | None = None,
    operation: str = "create",
    type: str | None = None,
    title: str | None = None,
    is_streaming: bool = False,
    styles: str | None = None,
    language: str = "javascript",
    *,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """
    Unified handler for managing Apps (create, update, delete).
    Wraps deprecated create_artifact logic but exposes "App" concept.
    """
    normalized_operation = _normalize_manage_operation(operation)
    if not normalized_operation:
        fallback_id = _normalize_identifier(app_id) if isinstance(app_id, str) and app_id.strip() else None
        return _app_error(
            app_id=fallback_id,
            code="INVALID_OPERATION",
            message=(
                f"Unsupported operation '{operation}'. "
                f"Use one of {', '.join(_SUPPORTED_MANAGE_OPERATIONS)}."
            ),
        )

    validated_app_id, app_id_error = _validate_app_id(app_id)
    if app_id_error:
        return app_id_error

    storage_namespace = get_app_storage_namespace(_context)
    # create/upsert에서는 사용자가 지정한 app_id를 그대로 사용한다.
    # (유사 app_id 자동 보정이 신규 생성을 기존 앱 업데이트로 오인하지 않도록 보호)
    if normalized_operation in {"update", "patch", "delete"}:
        identifier, _ = _resolve_lookup_identifier(storage_namespace, validated_app_id)
    else:
        identifier = validated_app_id

    existing = _get_artifact(storage_namespace, identifier)
    content = code  # 'code' param maps to 'content'

    # Preserve the current runtime type when omitted, but honor an explicit type on any full-source mutation.
    artifact_type = type or (existing.get("artifact_type", "html") if existing else "html")
    search_text = _normalize_optional_param(search)
    replace_value: str | None = replace if isinstance(replace, str) else None
    if replace_value == "" and search_text is None and normalized_operation != "patch":
        replace_value = None

    # 1. DELETE Operation
    if normalized_operation == "delete":
        try:
            deleted = await _delete_artifact_internal_async(storage_namespace, identifier)
        except ViewportRegistryLockError as exc:
            return _lock_error_payload(app_id=identifier, storage_namespace=storage_namespace, exc=exc)
        if deleted:
            from .capture import close_capture_browser_session_for_app

            await close_capture_browser_session_for_app(
                namespace=storage_namespace,
                app_id=identifier,
            )
            return {
                "status": "deleted",
                "app_id": identifier,
                "persisted_at": datetime.now(UTC).isoformat(),
            }
        return _not_found_with_namespace_diagnostics(
            app_id=identifier,
            storage_namespace=storage_namespace,
            action_hint="Use operation='create' to create it first.",
        )

    # 2. CREATE / UPDATE / PATCH Operation
    patch_fields_present = search_text is not None or replace_value is not None
    is_patch = normalized_operation == "patch" or (normalized_operation in {"update", "upsert"} and patch_fields_present)
    if is_patch and (search_text is None or replace_value is None):
        missing_fields: list[str] = []
        if search_text is None:
            missing_fields.append("search")
        if replace_value is None:
            missing_fields.append("replace")
        return _app_error(
            app_id=identifier,
            code="PATCH_ARGUMENT_MISSING",
            message=f"Patch requires: {', '.join(missing_fields)}.",
            hint="Provide a non-empty search and an explicit replace value; replace may be an empty string to delete.",
            missing_fields=missing_fields,
        )

    if normalized_operation == "update" and not existing:
        return _not_found_with_namespace_diagnostics(
            app_id=identifier,
            storage_namespace=storage_namespace,
            available_apps=[a["identifier"] for a in _list_artifacts_internal(storage_namespace)],
            action_hint="Use operation='create' to create it first, or operation='upsert'.",
        )

    # Code content is required for new app unless patch mode or streaming update.
    if not content and not is_patch and not is_streaming and not existing:
        return _app_error(
            app_id=identifier,
            code="CODE_REQUIRED",
            message="Code content is required to create a new app.",
            hint="Provide 'code' for create/upsert when the app does not exist.",
        )

    if is_patch:
        # Resolve existing content
        if not existing:
            return _not_found_with_namespace_diagnostics(
                app_id=identifier,
                storage_namespace=storage_namespace,
                available_apps=[a["identifier"] for a in _list_artifacts_internal(storage_namespace)],
                action_hint="Use operation='create' to create it first.",
            )

        original_content = existing.get("content", "")
        new_content, applied, patch_msg = _apply_patch(original_content, search_text or "", replace_value or "")

        if not applied:
            return _app_error(
                app_id=identifier,
                code="PATCH_FAILED",
                message=f"Patch failed: {patch_msg}",
                hint="Use a more unique search snippet including nearby lines.",
            )

        content = new_content
        # Fall through to update using new content

    # Call create_artifact (which auto-handles updates)
    result = await create_artifact(
        content=content,
        identifier=identifier,
        artifact_type=artifact_type,
        title=title,
        styles=styles,
        language=language,
        skip_validation=is_streaming,
        _context=_context,
        **kwargs,
    )

    # Transform result to match manage_app output schema
    if not result.get("success"):
        if result.get("error_code") == "APP_ASSET_NOT_DURABLE":
            return {**result, "submitted_code_length": len(content or "")}
        if result.get("error_code") == "RESOURCE_LOCKED":
            passthrough = dict(result)
            passthrough.setdefault("app_id", result.get("identifier", identifier))
            return passthrough
        base_error = _app_error(
            app_id=result.get("identifier", identifier),
            code=result.get("error_code", "APP_VALIDATION_FAILED"),
            message=result.get("error") or result.get("error_message") or result.get("message") or "App operation failed.",
        )
        if isinstance(result.get("validation_errors"), list):
            for key in ("validation_errors", "validation_error_count", "validation_errors_truncated"):
                if key in result:
                    base_error[key] = result[key]
        base_error.update(
            {
                # Do not copy executable code into the public error result: the live
                # projection sanitizer may insert an omitted-chars marker, and Studio
                # must never mistake that display preview for runnable artifact source.
                "submitted_code_length": len(content) if isinstance(content, str) else 0,
                "type": artifact_type,
                "title": title or "App",
            }
        )
        return base_error

    # Success case
    status = "updated" if result.get("is_update") else "created"

    # 결과 페이로드 효율화:
    # - 기본적으로 code 본문은 생략
    # - return_content=true 일 때만 code 본문 반환
    # - include_code_in_result는 하위호환 옵션으로 유지
    if "return_content" in kwargs:
        return_content = _coerce_bool_param(kwargs.get("return_content"), default=False)
    else:
        return_content = _coerce_bool_param(kwargs.get("include_code_in_result"), default=False)
    return_visual_content = _coerce_bool_param(kwargs.get("return_visual_content"), default=True)

    # The registry source is authoritative after save-time asset promotion.
    # Returning the submitted source could leak a delivery URL that was replaced
    # before persistence and would make the tool receipt disagree with the app.
    saved_artifact = _get_artifact(storage_namespace, result["identifier"])
    output_code = saved_artifact.get("content") if saved_artifact else content

    # Pass through __visual_block__ from create_artifact result
    manage_result = {
        "status": status,
        "app_id": result["identifier"],
        "persisted_at": result.get("persisted_at"),
        "type": result.get("artifact_type", artifact_type),
        "version": result.get("version", 1),
    }

    if return_content and isinstance(output_code, str):
        manage_result["code"] = output_code

    # CRITICAL: Forward __visual_block__ from create_artifact for frontend processing
    if "__visual_block__" in result:
        visual_block = result["__visual_block__"]
        if isinstance(visual_block, dict):
            visual_payload = dict(visual_block)
            content_blob = visual_payload.get("content")
            if isinstance(content_blob, str) and not return_visual_content:
                visual_payload.pop("content", None)
                visual_payload["content_omitted"] = True
                visual_payload["content_length"] = len(content_blob)

            manage_result["__visual_block__"] = visual_payload
        else:
            manage_result["__visual_block__"] = visual_block

    return manage_result


async def get_app_version(
    app_id: str,
    version: int,
    *,
    include_code: bool = False,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """
    Get a specific version of an app.

    Use this to view previous versions of an app without modifying the current version.
    Like Claude's version dropdown, allows reviewing historical changes.

    Args:
        app_id: App identifier (kebab-case)
        version: Version number to retrieve (1-indexed)

    Returns:
        App data at that version, or error if not found
    """
    validated_app_id, app_id_error = _validate_app_id(app_id)
    if app_id_error:
        return app_id_error

    parsed_version, version_error = _validate_version(version)
    if version_error:
        version_error["app_id"] = validated_app_id
        return version_error

    storage_namespace = get_app_storage_namespace(_context)
    identifier, current, total_versions, version_data, prev_data, available_apps = await asyncio.to_thread(
        _read_app_version_snapshot,
        storage_namespace,
        validated_app_id,
        parsed_version,
    )
    if not current:
        return _not_found_with_namespace_diagnostics(
            app_id=identifier,
            storage_namespace=storage_namespace,
            available_apps=available_apps,
        )

    if parsed_version > total_versions:
        return _app_error(
            app_id=identifier,
            code="VERSION_NOT_FOUND",
            message=f"Version {parsed_version} not found. App has versions 1-{total_versions}.",
            retriable=False,
        )

    version_data = version_data or {}
    code_text = version_data.get("content") if isinstance(version_data.get("content"), str) else ""
    resolved_include_code = _coerce_bool_param(include_code, default=False)
    summary = {
        "chars": len(code_text),
        "lines": code_text.count("\n") + 1 if code_text else 0,
        "is_current": parsed_version == total_versions,
    }
    change_log: dict[str, Any] | None = None
    if parsed_version > 1:
        prev_data = prev_data or {}
        prev_code = prev_data.get("content") if isinstance(prev_data.get("content"), str) else ""
        stats = (_calculate_diff_info(prev_code, code_text) or {}).get("stats") or {}
        change_log = {
            "from_version": parsed_version - 1,
            "added": int(stats.get("added", 0)),
            "removed": int(stats.get("removed", 0)),
        }

    payload = {
        "app_id": identifier,
        "version": parsed_version,
        "type": version_data.get("artifact_type", "react"),
        "persisted_at": version_data.get("_persisted_at"),
        "summary": summary,
    }
    if resolved_include_code:
        payload["code"] = code_text
    if change_log is not None:
        payload["change_log"] = change_log
    return payload


async def list_app_versions(
    app_id: str,
    *,
    limit: Any = None,
    page_token: Any = None,
    _context: dict[str, Any] | None = None,
    **kwargs,
) -> dict[str, Any]:
    """
    List all versions of an app (Claude-style version dropdown data).

    Args:
        app_id: App identifier (kebab-case)

    Returns:
        List of all versions with summary info
    """
    validated_app_id, app_id_error = _validate_app_id(app_id)
    if app_id_error:
        return app_id_error

    pagination_requested = limit is not None or page_token not in (None, "")
    resolved_limit: int | None = None
    offset = 0
    if pagination_requested:
        resolved_limit, limit_error = _resolve_list_limit(limit)
        if limit_error:
            limit_error["app_id"] = validated_app_id
            return limit_error
        offset, token_error = _resolve_page_offset(page_token)
        if token_error:
            token_error["app_id"] = validated_app_id
            return token_error

    storage_namespace = get_app_storage_namespace(_context)
    identifier, current, versions = await asyncio.to_thread(
        _read_app_versions_snapshot,
        storage_namespace,
        validated_app_id,
    )
    if not current:
        return _not_found_with_namespace_diagnostics(
            app_id=identifier,
            storage_namespace=storage_namespace,
        )

    current_version = len(versions)
    if not pagination_requested:
        return {
            "app_id": identifier,
            "current_version": current_version,
            "versions": versions,
        }

    if offset > current_version:
        offset = current_version
    page_end = offset + int(resolved_limit)
    versions_page = versions[offset:page_end]
    payload: dict[str, Any] = {
        "app_id": identifier,
        "count": len(versions_page),
        "total_count": current_version,
        "current_version": current_version,
        "versions": versions_page,
    }
    if page_end < current_version:
        payload["next_page_token"] = str(page_end)
    return payload


async def restore_app_version(
    app_id: str, version: int, *, _context: dict[str, Any] | None = None, **kwargs
) -> dict[str, Any]:
    """
    Restore an app to a previous version (creates new version with old content).

    Args:
        app_id: App identifier (kebab-case)
        version: Version number to restore (1-indexed)

    Returns:
        The newly created version
    """
    validated_app_id, app_id_error = _validate_app_id(app_id)
    if app_id_error:
        return app_id_error

    parsed_version, version_error = _validate_version(version)
    if version_error:
        version_error["app_id"] = validated_app_id
        return version_error

    storage_namespace = get_app_storage_namespace(_context)
    identifier, current, total_versions, old_version_data = await asyncio.to_thread(
        _read_restore_snapshot,
        storage_namespace,
        validated_app_id,
        parsed_version,
    )
    if not current:
        return _not_found_with_namespace_diagnostics(
            app_id=identifier,
            storage_namespace=storage_namespace,
        )
    if parsed_version > total_versions:
        return _app_error(
            app_id=identifier,
            code="VERSION_NOT_FOUND",
            message=f"Version {parsed_version} not found. App has versions 1-{total_versions}.",
            retriable=False,
        )

    if not old_version_data:
        return _app_error(
            app_id=identifier,
            code="VERSION_NOT_FOUND",
            message=f"Could not retrieve version {parsed_version}.",
            retriable=False,
        )

    result = await create_artifact(
        content=old_version_data.get("content"),
        identifier=identifier,
        artifact_type=old_version_data.get("artifact_type", "react"),
        title=old_version_data.get("title", "App"),
        styles=old_version_data.get("styles", ""),
        language=old_version_data.get("language", "javascript"),
        skip_validation=True,
        asset_dependencies=(
            list(old_version_data.get("asset_dependencies") or [])
            if "asset_dependencies" in old_version_data
            else None
        ),
        _context=_context,
    )

    if not result.get("success"):
        if result.get("error_code") == "RESOURCE_LOCKED":
            passthrough = dict(result)
            passthrough.setdefault("app_id", identifier)
            return passthrough
        return _app_error(
            app_id=identifier,
            code=result.get("error_code", "RESTORE_FAILED"),
            message=f"Failed to restore: {result.get('error') or result.get('message')}",
        )

    restored: dict[str, Any] = {
        "app_id": identifier,
        "persisted_at": result.get("persisted_at"),
        "restored_from_version": parsed_version,
        "version": result.get("version", 1),
        "viewport_id": result.get("viewport_id"),
        "type": result.get("artifact_type"),
    }

    # A restore changes what the app renders, so an already-open viewport must
    # refresh. __visual_block__ is the only render payload the frontend gets;
    # dropping it here left the viewport showing the pre-restore version until
    # the user clicked the card again. The AI-facing projection strips this key
    # (compact_visual_result_for_tool_result), so forwarding it does not grow
    # model context.
    visual_block = result.get("__visual_block__")
    if isinstance(visual_block, dict):
        restored["__visual_block__"] = visual_block

    return restored
