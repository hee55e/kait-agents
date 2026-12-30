"""Filesystem management: export attachment URL to workspace path."""

from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import urlparse

from kait_os_main.core.config import Config as CoreConfig
from kait_os_main.services.assets import AssetContractError, get_assets_service

from ..contracts import filesystem_public_handler
from ..core.errors import (
    FS_INTERNAL_ERROR,
    FS_NOT_FOUND,
    FS_PERMISSION_DENIED,
    FS_VALIDATION_FAILED,
)
from ..core.params import coerce_bool
from ..core.size_fields import apply_size_fields

logger = logging.getLogger(__name__)


def _derive_attachment_source_path(source_url: str) -> tuple[str | None, str | None]:
    raw = str(source_url or "").strip()
    parsed = urlparse(raw)
    path = parsed.path or raw.split("?", 1)[0].split("#", 1)[0]
    if not path.startswith("/files/attachments/"):
        return None, None

    relative_key = path[len("/files/") :].lstrip("/").replace("\\", "/")
    parts = [part for part in relative_key.split("/") if part]
    if not parts or "." in parts or ".." in parts:
        return None, None
    return "/".join(parts), str(CoreConfig.FILES_DIR / Path(*parts))


def _map_asset_error(error: AssetContractError) -> str:
    if error.error_code in {"asset_not_found", "path_not_found"}:
        return FS_NOT_FOUND
    if error.error_code in {
        "invalid_source",
        "invalid_source_kind",
        "invalid_destination",
        "destination_required",
        "destination_exists",
    }:
        return FS_VALIDATION_FAILED
    return FS_INTERNAL_ERROR


@filesystem_public_handler()
async def export_attachment_to_workspace(params: dict, context: dict | None = None) -> dict:
    """
    Compat wrapper.

    Legacy filesystem tool surface는 유지하되, 실제 attachment ingest/export owner는
    `services.assets` 경계로 수렴시킨다.
    """
    source_url = params.get("source_url")
    destination = params.get("destination")
    overwrite = coerce_bool(params.get("overwrite", False), False)

    if not source_url or not destination:
        return {
            "error": "source_url and destination are required",
            "error_code": FS_VALIDATION_FAILED,
            "detail": {"required": ["source_url", "destination"]},
        }

    destination_path = Path(str(destination))

    try:
        payload = await get_assets_service().materialize(
            {
                "action": "materialize",
                "source": {
                    "kind": "attachment_url",
                    "value": str(source_url),
                },
                "destination": str(destination),
                "overwrite": overwrite,
            },
            context=context,
        )
        materialized = payload.get("materialized") if isinstance(payload.get("materialized"), dict) else {}
        file_size = int(materialized.get("bytes_copied") or 0)

        exported_path = str(Path(str(materialized.get("workspace_path") or destination)))
        source_key, source_path = _derive_attachment_source_path(str(source_url))
        response_payload = {
            "source_url": str(source_url),
            "source_key": source_key,
            "source_path": source_path,
            "destination_path": exported_path,
            "filename": str((payload.get("asset") or {}).get("filename") or destination_path.name),
            "mime_type": (payload.get("asset") or {}).get("mime_type"),
            "bytes_copied": file_size,
            "overwritten": bool(materialized.get("overwritten", False)),
            "message": f"Attachment exported: {exported_path}",
        }
        apply_size_fields(response_payload, on_disk_bytes=file_size, normalized_utf8_bytes=file_size)
        return response_payload
    except AssetContractError as error:
        response = {
            "error": str(error),
            "error_code": _map_asset_error(error),
        }
        if error.detail:
            response["detail"] = error.detail
        return response
    except PermissionError as error:
        return {"error": str(error), "error_code": FS_PERMISSION_DENIED}
    except Exception as error:
        logger.error("Error exporting attachment to workspace: %s", error, exc_info=True)
        return {"error": str(error), "error_code": FS_INTERNAL_ERROR}


__all__ = [
    "export_attachment_to_workspace",
]
