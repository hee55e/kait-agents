from .app import (
    create_artifact,
    ui_app,
    # Version Management (Claude-style)
    get_app_version,
    list_app_versions,
    list_artifacts,
    manage_app,
    restore_app_version,
    update_artifact,
)
from .manager import close_viewport, create_viewport, list_viewports, viewport_action

# Combined tools dictionary for Handler Registry
VIEWPORT_TOOLS = {
    # Session Management
    "create_viewport": create_viewport,
    "viewport_action": viewport_action,
    "close_viewport": close_viewport,
    "list_viewports": list_viewports,
    # Canonical action-first UI App facade
    "ui_app": ui_app,
    # App Management (Artifacts)
    "manage_app": manage_app,
    "create_artifact": create_artifact,
    "update_artifact": update_artifact,
    "list_artifacts": list_artifacts,
    # Version Management (Claude-style)
    "get_app_version": get_app_version,
    "list_app_versions": list_app_versions,
    "restore_app_version": restore_app_version,
}
