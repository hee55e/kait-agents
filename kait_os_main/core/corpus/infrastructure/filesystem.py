import os
from datetime import datetime
from pathlib import Path

import aiofiles


class FilesystemManager:
    """
    Manages physical file operations for the Corpus.
    Enforces security boundaries (Sandbox) and provides async I/O.
    """

    def __init__(self, root_dir: str):
        self.root_path = Path(root_dir).resolve()
        # Ensure root exists
        if not self.root_path.exists():
            self.root_path.mkdir(parents=True, exist_ok=True)

    def _resolve_path(self, relative_path: str) -> Path:
        """
        Securely resolves a relative path to an absolute path within the root.
        Prevents directory traversal attacks.
        """
        # Remove leading slashes to ensure it's treated as relative
        clean_rel = relative_path.lstrip("/\\")
        full_path = (self.root_path / clean_rel).resolve()

        # Security Check: Must be inside root_path
        if not str(full_path).startswith(str(self.root_path)):
            raise ValueError(f"Access Denied: Path '{relative_path}' is outside storage root.")

        return full_path

    async def read_file(self, relative_path: str) -> bytes | None:
        """Reads huge files as bytes async."""
        path = self._resolve_path(relative_path)
        if not path.exists() or not path.is_file():
            return None

        async with aiofiles.open(path, "rb") as f:
            return await f.read()

    async def read_text(self, relative_path: str) -> str | None:
        """Reads text files async."""
        path = self._resolve_path(relative_path)
        if not path.exists() or not path.is_file():
            return None

        async with aiofiles.open(path, encoding="utf-8") as f:
            return await f.read()

    async def write_file(self, relative_path: str, data: bytes) -> tuple[str, dict]:
        """
        Writes bytes to file. Returns absolute path string and stats.
        """
        path = self._resolve_path(relative_path)

        # Ensure parent dir exists
        path.parent.mkdir(parents=True, exist_ok=True)

        async with aiofiles.open(path, "wb") as f:
            await f.write(data)

        return str(path), self._get_file_stats(path)

    async def write_text(self, relative_path: str, content: str) -> tuple[str, dict]:
        """Writes text to file."""
        path = self._resolve_path(relative_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        async with aiofiles.open(path, "w", encoding="utf-8") as f:
            await f.write(content)

        return str(path), self._get_file_stats(path)

    async def delete_file(self, relative_path: str) -> bool:
        path = self._resolve_path(relative_path)
        if path.exists() and path.is_file():
            os.remove(path)
            return True
        return False

    def _get_file_stats(self, path: Path) -> dict:
        """Extracts simple metadata from filesystem."""
        stat = path.stat()
        return {
            "size": stat.st_size,
            "created_at": datetime.fromtimestamp(stat.st_ctime),
            "updated_at": datetime.fromtimestamp(stat.st_mtime),
            "extension": path.suffix.lower().lstrip("."),
        }

    async def list_files(self, directory: str = "") -> list:
        """Lists files in a subdirectory."""
        dir_path = self._resolve_path(directory)
        if not dir_path.exists() or not dir_path.is_dir():
            return []

        files = []
        for p in dir_path.rglob("*"):
            if p.is_file():
                rel_path = p.relative_to(self.root_path)
                files.append(str(rel_path))
        return files
