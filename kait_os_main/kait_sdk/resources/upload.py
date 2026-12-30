"""
Upload Resource

API wrapper for file uploads.
"""

from collections.abc import Callable
from pathlib import Path

from kait_os_main.kait_sdk.models import UploadResponse
from kait_os_main.kait_sdk.resources.base import BaseResource


class UploadResource(BaseResource):
    """
    Upload API operations.

    Handles file uploads to the server.
    """

    async def upload_connector_icon(
        self,
        file_path: Path | str,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> UploadResponse:
        """
        Upload connector icon image.

        Args:
            file_path: Path to image file (PNG, JPG, SVG, etc.)
            on_progress: Optional progress callback(bytes_sent, total_bytes)

        Returns:
            UploadResponse with URL and filename

        Raises:
            KAITAPIException: If upload fails or file type not supported

        Example:
            >>> def progress(sent, total):
            ...     print(f"Uploading: {sent}/{total} bytes")
            ...
            >>> response = await client.upload.upload_connector_icon(
            ...     "icon.png",
            ...     on_progress=progress
            ... )
            >>> print(f"Uploaded to: {response.url}")
        """
        files = self._prepare_upload_file(file_path=file_path, on_progress=on_progress)
        response = await self._request("POST", "/api/v1/upload/connector-icon", files=files)
        return UploadResponse(**response)

    async def upload_profile_image(
        self,
        file_path: Path | str,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> UploadResponse:
        """
        Upload a profile image file.

        Args:
            file_path: Path to profile image file
            on_progress: Optional progress callback(bytes_sent, total_bytes)

        Returns:
            UploadResponse with URL and filename
        """
        files = self._prepare_upload_file(file_path=file_path, on_progress=on_progress)
        response = await self._request("POST", "/api/v1/upload/profile-image", files=files)
        return UploadResponse(**response)

    async def upload_identity_image(
        self,
        file_path: Path | str,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> UploadResponse:
        """
        Upload an identity image file.

        Args:
            file_path: Path to identity image file
            on_progress: Optional progress callback(bytes_sent, total_bytes)

        Returns:
            UploadResponse with URL and filename
        """
        files = self._prepare_upload_file(file_path=file_path, on_progress=on_progress)
        response = await self._request("POST", "/api/v1/upload/identity-image", files=files)
        return UploadResponse(**response)

    async def delete_connector_icon(self, filename: str) -> None:
        """
        Delete uploaded connector icon.

        Args:
            filename: Filename to delete (from UploadResponse.filename)

        Example:
            >>> await client.upload.delete_connector_icon("abc123.png")
        """
        await self._request(
            "DELETE",
            f"/api/v1/upload/connector-icon/{filename}",
        )

    def _prepare_upload_file(
        self,
        *,
        file_path: Path | str,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> dict[str, tuple[str, bytes, str]]:
        file_path = Path(file_path)

        if not file_path.exists():
            from kait_os_main.kait_sdk.exceptions import KAITAPIException

            raise KAITAPIException(
                status_code=400,
                detail=f"File not found: {file_path}",
            )

        file_size = file_path.stat().st_size
        with file_path.open("rb") as file:
            file_data = file.read()

        if on_progress:
            on_progress(file_size, file_size)

        return {"file": (file_path.name, file_data, self._guess_mime_type(file_path))}

    @staticmethod
    def _guess_mime_type(file_path: Path) -> str:
        """Guess MIME type from file extension."""
        ext = file_path.suffix.lower()
        mime_types = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".svg": "image/svg+xml",
            ".gif": "image/gif",
            ".webp": "image/webp",
        }
        return mime_types.get(ext, "application/octet-stream")
