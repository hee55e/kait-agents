"""
KAIT SDK File Browser Models - File system navigation and path validation
"""

from pydantic import BaseModel


class DirectoryItem(BaseModel):
    """디렉토리 아이템 정보"""

    name: str
    path: str
    is_dir: bool
    is_file: bool
    size: int | None = None


class DirectoryListing(BaseModel):
    """디렉토리 목록"""

    current_path: str
    parent_path: str | None
    directories: list[DirectoryItem]
    files: list[DirectoryItem]
    total_items: int


class PathValidation(BaseModel):
    """경로 검증 결과"""

    valid: bool
    is_dir: bool = False
    is_file: bool = False
    absolute_path: str | None = None
    error: str | None = None
