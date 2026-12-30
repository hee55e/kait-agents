"""Storage factory (DI boundary)."""

from __future__ import annotations

from typing import Any

from kait_os_main.core.config import Config as CoreConfig
from kait_os_main.core.interfaces.storage import StorageLocation
from kait_os_main.core.storage.router import StorageRouter
from kait_os_main.services.system import app_paths
from kait_os_main.services.system.config_provider import load_storage_locations


def _default_locations() -> list[StorageLocation]:
    logs_root = CoreConfig.STORAGE_ROOT / "logs"
    return [
        StorageLocation(domain="user", provider="local", root=str(app_paths.get_user_storage_root())),
        StorageLocation(domain="assets", provider="local", root=str(CoreConfig.ASSETS_DIR)),
        StorageLocation(domain="videos", provider="local", root=str(CoreConfig.VIDEO_ASSETS_DIR)),
        StorageLocation(domain="audios", provider="local", root=str(CoreConfig.AUDIO_ASSETS_DIR)),
        StorageLocation(domain="ai_content", provider="local", root=str(CoreConfig.AI_CONTENT_DIR)),
        StorageLocation(domain="files", provider="local", root=str(CoreConfig.FILES_DIR)),
        StorageLocation(domain="attachments", provider="local", root=str(CoreConfig.ATTACHMENTS_DIR)),
        StorageLocation(domain="logs", provider="local", root=str(logs_root)),
        StorageLocation(domain="temp", provider="local", root=str(app_paths.get_temp_root())),
        StorageLocation(domain="package", provider="local", root=str(app_paths.get_package_root())),
    ]


def get_storage_router(context: dict[str, Any] | None = None, audit_hook: Any | None = None) -> StorageRouter:
    context = context or {}
    locations = load_storage_locations(context)
    if not locations:
        locations = _default_locations()
    return StorageRouter(locations=locations, context=context, audit_hook=audit_hook)
