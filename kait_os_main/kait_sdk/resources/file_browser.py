"""
File Browser Resource

API wrapper for local file system browsing.
Allows selecting files/directories from the server's file system.
"""

from kait_os_main.kait_sdk.models import DirectoryItem, DirectoryListing, PathValidation
from kait_os_main.kait_sdk.resources.base import BaseResource


class FileBrowserResource(BaseResource):
    """
    File Browser API operations.

    Enables browsing the server's local file system for path selection.
    """

    async def list_directory(
        self,
        path: str | None = None,
    ) -> DirectoryListing:
        """
        List directory contents.

        Args:
            path: Directory path to list (defaults to home directory)

        Returns:
            DirectoryListing with subdirectories and files

        Example:
            >>> listing = await client.file_browser.list_directory("/home/user/Documents")
            >>> for dir in listing.directories:
            ...     print(f"📁 {dir.name}")
            >>> for file in listing.files:
            ...     print(f"📄 {file.name} ({file.size} bytes)")
        """
        params = {}
        if path:
            params["path"] = path

        response = await self._request(
            "GET",
            "/api/v1/file-browser/list",
            params=params,
        )

        # Parse response
        directories = [DirectoryItem(**item) for item in response.get("directories", [])]
        files = [DirectoryItem(**item) for item in response.get("files", [])]

        return DirectoryListing(
            current_path=response["current_path"],
            parent_path=response.get("parent_path"),
            directories=directories,
            files=files,
            total_items=response.get("total_items", len(directories) + len(files)),
        )

    async def get_drives(self) -> list[DirectoryItem]:
        """
        Get available drives (Windows only).

        Returns:
            List of DirectoryItem for each drive

        Example:
            >>> drives = await client.file_browser.get_drives()
            >>> for drive in drives:
            ...     print(f"{drive.name}: {drive.path}")
        """
        response = await self._request(
            "GET",
            "/api/v1/file-browser/drives",
        )

        # Backend contract returns list[dict].
        if not isinstance(response, list):
            raise TypeError("Expected list response from /api/v1/file-browser/drives")

        return [DirectoryItem(**item) for item in response]

    async def validate_path(self, path: str) -> PathValidation:
        """
        Validate if path exists and is accessible.

        Args:
            path: Path to validate

        Returns:
            PathValidation result

        Example:
            >>> result = await client.file_browser.validate_path("/tmp/test")
            >>> if result.valid:
            ...     print("Path is valid")
        """
        response = await self._request(
            "POST",
            "/api/v1/file-browser/validate",
            params={"path": path},  # Query parameter as per router
        )

        return PathValidation(**response)

    async def get_home_directory(self) -> str:
        """
        Get user's home directory path.

        Returns:
            Home directory path

        Example:
            >>> home = await client.file_browser.get_home_directory()
            >>> print(home)  # "/home/user" or "C:\\Users\\User"
        """
        response = await self._request(
            "GET",
            "/api/v1/file-browser/list",
        )

        return response.get("current_path", "")

    async def get_recent_paths(self) -> list[str]:
        """
        Get recently accessed file-system paths.

        Returns:
            List of recent paths
        """
        response = await self._request("GET", "/api/v1/file-browser/recent")
        if isinstance(response, list):
            return [str(item) for item in response]
        return [str(item) for item in response.get("paths", [])]

    async def read_content(self, path: str) -> dict:
        """
        Read text content from a file path.

        Args:
            path: File path to read

        Returns:
            File content payload
        """
        return await self._request(
            "GET",
            "/api/v1/file-browser/content",
            params={"path": path},
        )

    async def read_raw(self, path: str) -> bytes:
        """
        Read raw bytes from a file path.

        Args:
            path: File path to read

        Returns:
            Raw file bytes
        """
        headers = await self._auth.get_headers()
        response = await self._http_client.get(
            f"{self._base_url}/api/v1/file-browser/raw",
            params={"path": path},
            headers=headers,
        )
        if response.status_code >= 400:
            from kait_os_main.kait_sdk.exceptions import KAITAPIException

            raise KAITAPIException.from_response(response)
        return response.content

    async def read_preview_pdf(self, path: str) -> bytes:
        """
        Read a converted PDF preview for an office document file path.

        Args:
            path: Office document file path to preview

        Returns:
            Rendered PDF preview bytes
        """
        headers = await self._auth.get_headers()
        response = await self._http_client.get(
            f"{self._base_url}/api/v1/file-browser/preview/pdf",
            params={"path": path},
            headers=headers,
        )
        if response.status_code >= 400:
            from kait_os_main.kait_sdk.exceptions import KAITAPIException

            raise KAITAPIException.from_response(response)
        return response.content

    async def write_content(self, path: str, content: str) -> dict:
        """
        Write text content to a file path.

        Args:
            path: Destination file path
            content: Text content

        Returns:
            Write result payload
        """
        return await self._request(
            "POST",
            "/api/v1/file-browser/write",
            json={"path": path, "content": content},
        )

    async def create_file(self, path: str, name: str) -> dict:
        """
        Create a new file in the target directory.

        Args:
            path: Parent directory path
            name: File name

        Returns:
            Create result payload
        """
        return await self._request(
            "POST",
            "/api/v1/file-browser/create-file",
            json={"path": path, "name": name},
        )

    async def create_folder(self, path: str, name: str) -> dict:
        """
        Create a new folder in the target directory.

        Args:
            path: Parent directory path
            name: Folder name

        Returns:
            Create result payload
        """
        return await self._request(
            "POST",
            "/api/v1/file-browser/create-folder",
            json={"path": path, "name": name},
        )

    async def delete_item(self, path: str) -> dict:
        """
        Delete a file or folder.

        Args:
            path: Target path

        Returns:
            Delete result payload
        """
        return await self._request(
            "POST",
            "/api/v1/file-browser/delete",
            json={"path": path},
        )

    async def rename_item(self, path: str, new_name: str) -> dict:
        """
        Rename a file or folder.

        Args:
            path: Current path
            new_name: New item name

        Returns:
            Rename result payload
        """
        return await self._request(
            "POST",
            "/api/v1/file-browser/rename",
            json={"path": path, "new_name": new_name},
        )

    async def copy_or_move_item(
        self,
        source_path: str,
        dest_path: str,
        is_move: bool = False,
    ) -> dict:
        """
        Copy or move an item.

        Args:
            source_path: Source item path
            dest_path: Destination directory path
            is_move: True for move, False for copy

        Returns:
            Copy/move result payload
        """
        return await self._request(
            "POST",
            "/api/v1/file-browser/copy-move",
            json={"source_path": source_path, "dest_path": dest_path, "is_move": is_move},
        )
